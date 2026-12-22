#include "cdp_ws.h"

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../win_compat.h"
#ifndef _WIN32
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>
#endif

#define FV_CDP_MAX_SERVERS 8
#define FV_CDP_MAX_CLIENTS 16

typedef struct {
  int fd;
  int32_t id;
} CdpClient;

typedef struct {
  int in_use;
  int listen_fd;
  int port;
  int32_t next_client_id;
  CdpClient clients[FV_CDP_MAX_CLIENTS];
} CdpServer;

static pthread_mutex_t g_cdp_mu = PTHREAD_MUTEX_INITIALIZER;
static CdpServer g_servers[FV_CDP_MAX_SERVERS];

static void client_reset(CdpClient *client) {
  if (client->fd >= 0) fv_sock_close(client->fd);
  client->fd = -1;
  client->id = 0;
}

static CdpServer *find_server(int32_t handle) {
  if (handle < 1 || handle > FV_CDP_MAX_SERVERS) return NULL;
  CdpServer *server = &g_servers[handle - 1];
  return server->in_use ? server : NULL;
}

static CdpClient *find_client(CdpServer *server, int32_t id) {
  if (!server || id <= 0) return NULL;
  for (int i = 0; i < FV_CDP_MAX_CLIENTS; ++i) {
    if (server->clients[i].id == id) return &server->clients[i];
  }
  return NULL;
}

static int set_nonblock(int fd) {
#ifdef _WIN32
  return fv_sock_set_nb(fd, 1);
#else
  int flags = fcntl(fd, F_GETFL, 0);
  if (flags < 0) return -1;
  return fcntl(fd, F_SETFL, flags | O_NONBLOCK);
#endif
}

/* Advance both spans under the same lock so separate frames cannot interleave. */
static int send_parts(int fd, const uint8_t *head, size_t head_len,
                      const uint8_t *payload, size_t payload_len) {
  int spins = 0;
  while (head_len || payload_len) {
#ifdef _WIN32
    WSABUF spans[2];
    DWORD count = 0, sent = 0;
    if (head_len) spans[count++] = (WSABUF){(ULONG)head_len, (CHAR *)head};
    if (payload_len) spans[count++] = (WSABUF){(ULONG)payload_len, (CHAR *)payload};
    int rc = WSASend(fv_sock_from_i32(fd), spans, count, &sent, 0, NULL, NULL);
    ssize_t n = rc == 0 ? (ssize_t)sent : -1;
#else
    struct iovec spans[2];
    size_t count = 0;
    if (head_len) spans[count++] = (struct iovec){(void *)head, head_len};
    if (payload_len) spans[count++] = (struct iovec){(void *)payload, payload_len};
    struct msghdr message = {0};
    message.msg_iov = spans;
    message.msg_iovlen = count;
#ifdef MSG_NOSIGNAL
    ssize_t n = sendmsg(fd, &message, MSG_NOSIGNAL);
#else
    ssize_t n = sendmsg(fd, &message, 0);
#endif
#endif
    if (n > 0) {
      size_t sent_total = (size_t)n;
      if (sent_total < head_len) {
        head += sent_total;
        head_len -= sent_total;
      } else {
        size_t sent_payload = sent_total - head_len;
        head_len = 0;
        if (sent_payload) payload += sent_payload;
        payload_len -= sent_payload;
      }
      spins = 0;
      continue;
    }
    if (n < 0 && fv_sock_eintr()) continue;
    if (n < 0 && fv_sock_wouldblock()) {
      if (++spins > 200) return -1;
#ifdef _WIN32
      WSAPOLLFD pfd = {fv_sock_from_i32(fd), POLLOUT, 0};
      WSAPoll(&pfd, 1, 5);
#else
      struct pollfd pfd = {fd, POLLOUT, 0};
      poll(&pfd, 1, 5);
#endif
      continue;
    }
    return -1;
  }
  return 0;
}

int32_t fv_cdp_listen(int32_t port) {
  if (port < 0 || port > 65535) return -1;
  fv_win_wsa_init();
  fv_sock_t s = socket(AF_INET, SOCK_STREAM, 0);
  if (s == FV_SOCK_INVALID) return -1;
  int fd = fv_sock_to_i32(s);

  int yes = 1;
  setsockopt(s, SOL_SOCKET, SO_REUSEADDR, (const char *)&yes, sizeof(yes));
#ifdef SO_NOSIGPIPE
  setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, (const char *)&yes, sizeof(yes));
#endif
  if (set_nonblock(fd) < 0) {
    fv_sock_close(fd);
    return -1;
  }

  struct sockaddr_in addr;
  memset(&addr, 0, sizeof(addr));
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK); /* STRICT 127.0.0.1 loopback only */
  addr.sin_port = htons((uint16_t)port);

  if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
    fv_sock_close(fd);
    return -1;
  }
  if (listen(s, 16) < 0) {
    fv_sock_close(fd);
    return -1;
  }

  socklen_t alen = sizeof(addr);
  if (getsockname(s, (struct sockaddr *)&addr, &alen) < 0) {
    fv_sock_close(fd);
    return -1;
  }
  int bound_port = (int)ntohs(addr.sin_port);

  pthread_mutex_lock(&g_cdp_mu);
  int slot = -1;
  for (int i = 0; i < FV_CDP_MAX_SERVERS; i++) {
    if (!g_servers[i].in_use) {
      slot = i;
      break;
    }
  }
  if (slot < 0) {
    pthread_mutex_unlock(&g_cdp_mu);
    fv_sock_close(fd);
    return -1;
  }
  CdpServer *srv = &g_servers[slot];
  memset(srv, 0, sizeof(*srv));
  srv->in_use = 1;
  srv->listen_fd = fd;
  srv->port = bound_port;
  srv->next_client_id = 1;
  for (int i = 0; i < FV_CDP_MAX_CLIENTS; i++) {
    srv->clients[i].fd = -1;
  }
  pthread_mutex_unlock(&g_cdp_mu);
  return slot + 1;
}

int32_t fv_cdp_port(int32_t handle) {
  if (handle < 1 || handle > FV_CDP_MAX_SERVERS) return -1;
  pthread_mutex_lock(&g_cdp_mu);
  CdpServer *srv = &g_servers[handle - 1];
  int32_t port = srv->in_use ? srv->port : -1;
  pthread_mutex_unlock(&g_cdp_mu);
  return port;
}

void fv_cdp_accept(int32_t handle) {
  pthread_mutex_lock(&g_cdp_mu);
  CdpServer *srv = find_server(handle);
  if (!srv) {
    pthread_mutex_unlock(&g_cdp_mu);
    return;
  }
  for (;;) {
    struct sockaddr_in peer;
    socklen_t plen = sizeof(peer);
    fv_sock_t cs = accept(fv_sock_from_i32(srv->listen_fd), (struct sockaddr *)&peer, &plen);
    if (cs == FV_SOCK_INVALID) break;
    int cfd = fv_sock_to_i32(cs);
    /* Defense-in-depth: verify peer is 127.0.0.1 */
    if (ntohl(peer.sin_addr.s_addr) != INADDR_LOOPBACK) {
      fv_sock_close(cfd);
      continue;
    }
    if (set_nonblock(cfd) < 0) {
      fv_sock_close(cfd);
      continue;
    }
#ifdef SO_NOSIGPIPE
    int yes = 1;
    setsockopt(cs, SOL_SOCKET, SO_NOSIGPIPE, (const char *)&yes, sizeof(yes));
#endif
    int cslot = -1;
    for (int i = 0; i < FV_CDP_MAX_CLIENTS; i++) {
      if (srv->clients[i].fd < 0) {
        cslot = i;
        break;
      }
    }
    if (cslot < 0) {
      fv_sock_close(cfd);
      continue;
    }
    srv->clients[cslot].fd = cfd;
    int32_t id;
    do {
      id = srv->next_client_id;
      srv->next_client_id = id == INT32_MAX ? 1 : id + 1;
    } while (find_client(srv, id));
    srv->clients[cslot].id = id;
  }

  pthread_mutex_unlock(&g_cdp_mu);
}

int32_t fv_cdp_client_at(int32_t handle, int32_t slot) {
  if (slot < 0 || slot >= FV_CDP_MAX_CLIENTS) return 0;
  pthread_mutex_lock(&g_cdp_mu);
  CdpServer *server = find_server(handle);
  int32_t id = server ? server->clients[slot].id : 0;
  pthread_mutex_unlock(&g_cdp_mu);
  return id;
}

int32_t fv_cdp_recv(int32_t handle, int32_t id, void *data, int32_t cap) {
  if (!data || cap <= 0) return -1;
  pthread_mutex_lock(&g_cdp_mu);
  CdpClient *client = find_client(find_server(handle), id);
  int32_t result = -1;
  if (client) {
    ssize_t n;
    do {
      n = fv_sock_recv(client->fd, data, cap, 0);
    } while (n < 0 && fv_sock_eintr());
    if (n > 0) result = (int32_t)n;
    else if (n < 0 && fv_sock_wouldblock()) result = 0;
    else client_reset(client);
  }
  pthread_mutex_unlock(&g_cdp_mu);
  return result;
}

int32_t fv_cdp_write(int32_t handle, int32_t id, const void *head, int32_t head_len,
                     const void *payload, int32_t payload_len) {
  if (head_len < 0 || payload_len < 0 || (!head && head_len) || (!payload && payload_len)) return -1;
  pthread_mutex_lock(&g_cdp_mu);
  CdpClient *client = find_client(find_server(handle), id);
  int result = client ? send_parts(client->fd, head, (size_t)head_len, payload, (size_t)payload_len) : -1;
  if (client && result < 0) client_reset(client);
  pthread_mutex_unlock(&g_cdp_mu);
  return result;
}

void fv_cdp_drop(int32_t handle, int32_t id) {
  pthread_mutex_lock(&g_cdp_mu);
  CdpClient *client = find_client(find_server(handle), id);
  if (client) client_reset(client);
  pthread_mutex_unlock(&g_cdp_mu);
}

void fv_cdp_close(int32_t handle) {
  if (handle < 1 || handle > FV_CDP_MAX_SERVERS) return;
  pthread_mutex_lock(&g_cdp_mu);
  CdpServer *srv = &g_servers[handle - 1];
  if (srv->in_use) {
    for (int i = 0; i < FV_CDP_MAX_CLIENTS; i++) {
      client_reset(&srv->clients[i]);
    }
    if (srv->listen_fd >= 0) {
      fv_sock_close(srv->listen_fd);
      srv->listen_fd = -1;
    }
    srv->in_use = 0;
    srv->port = 0;
  }
  pthread_mutex_unlock(&g_cdp_mu);
}

int32_t fv_cdp_active_count(void) {
  pthread_mutex_lock(&g_cdp_mu);
  int32_t count = 0;
  for (int i = 0; i < FV_CDP_MAX_SERVERS; i++) {
    if (g_servers[i].in_use) {
      count++;
      for (int j = 0; j < FV_CDP_MAX_CLIENTS; j++) {
        if (g_servers[i].clients[j].fd >= 0) count++;
      }
    }
  }
  pthread_mutex_unlock(&g_cdp_mu);
  return count;
}

/* -------------------- Loopback Test Client Helpers -------------------- */

int32_t fv_cdp_client_connect(int32_t port) {
  if (port <= 0 || port > 65535) return -1;
  fv_win_wsa_init();
  fv_sock_t s = socket(AF_INET, SOCK_STREAM, 0);
  if (s == FV_SOCK_INVALID) return -1;
  int fd = fv_sock_to_i32(s);
#ifdef SO_NOSIGPIPE
  int yes = 1;
  setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, (const char *)&yes, sizeof(yes));
#endif
  struct sockaddr_in addr;
  memset(&addr, 0, sizeof(addr));
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  addr.sin_port = htons((uint16_t)port);
  if (connect(s, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
    fv_sock_close(fd);
    return -1;
  }
  set_nonblock(fd);
  return fd;
}

int32_t fv_cdp_client_send_raw(int32_t fd, const void *data, int32_t len) {
  if (fd < 0 || len < 0 || (!data && len > 0)) return -1;
  return send_parts(fd, NULL, 0, data, (size_t)len) < 0 ? -1 : len;
}

int32_t fv_cdp_client_recv_raw(int32_t fd, void *out_buf, int32_t cap, int32_t timeout_ms) {
  if (fd < 0 || !out_buf || cap <= 0) return -1;
#ifdef _WIN32
  WSAPOLLFD pfd;
  pfd.fd = fv_sock_from_i32(fd);
  pfd.events = POLLIN;
  pfd.revents = 0;
  int pr = WSAPoll(&pfd, 1, timeout_ms > 0 ? timeout_ms : 1);
#else
  struct pollfd pfd;
  pfd.fd = fd;
  pfd.events = POLLIN;
  pfd.revents = 0;
  int pr = poll(&pfd, 1, timeout_ms > 0 ? timeout_ms : 1);
#endif
  if (pr <= 0) return 0;
  ssize_t n = fv_sock_recv(fd, out_buf, (size_t)cap, 0);
  if (n < 0) {
    if (fv_sock_wouldblock()) return 0;
    return -1;
  }
  return (int32_t)n;
}

void fv_cdp_client_close(int32_t fd) {
  if (fd >= 0) fv_sock_close(fd);
}
