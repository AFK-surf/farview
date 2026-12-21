/* Farview loopback HTTP test server for E2E RFC 9111 / cookie / password tests.
 * Split out of storage_sqlite.c when SQLite storage migrated to pure Pion (`packages/sqlite`).
 * Zero SQLite / dlopen / libsqlite3 references.
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../win_compat.h"
#ifndef _WIN32
#include <netinet/in.h>
#include <pthread.h>
#include <sys/socket.h>
#include <unistd.h>
#endif

typedef struct {
  int srv_fd;
  int max_reqs;
} FvCacheHttpCfg;

static volatile int32_t g_test_http_hits = 0;
static int g_test_http_flips = 0;

static void *fv_cache_http_thread(void *arg) {
  FvCacheHttpCfg *cfg = (FvCacheHttpCfg *)arg;
  int srv = cfg->srv_fd;
  int max_reqs = cfg->max_reqs;
  free(cfg);

  for (int i = 0; i < max_reqs; i++) {
    int c = accept(srv, NULL, NULL);
    if (c < 0) break;
    char req[4096];
    ssize_t n = recv(c, req, sizeof(req) - 1, 0);
    if (n > 0) {
      req[n] = '\0';
      __sync_fetch_and_add(&g_test_http_hits, 1);
      const char *resp = NULL;
      if (strstr(req, "GET /cached ")) {
        resp =
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/plain\r\n"
          "Cache-Control: max-age=3600\r\n"
          "Content-Length: 9\r\n"
          "Connection: close\r\n\r\n"
          "cached-v1";
      } else if (strstr(req, "GET /nostore ")) {
        resp =
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/plain\r\n"
          "Cache-Control: no-store\r\n"
          "Content-Length: 15\r\n"
          "Connection: close\r\n\r\n"
          "secret-no-store";
      } else if (strstr(req, "GET /etag ")) {
        if (strstr(req, "If-None-Match: \"v1\"") || strstr(req, "if-none-match: \"v1\"")) {
          resp =
            "HTTP/1.1 304 Not Modified\r\n"
            "Cache-Control: max-age=3600\r\n"
            "ETag: \"v1\"\r\n"
            "Connection: close\r\n\r\n";
        } else {
          resp =
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/plain\r\n"
            "Cache-Control: max-age=0\r\n"
            "ETag: \"v1\"\r\n"
            "Content-Length: 12\r\n"
            "Connection: close\r\n\r\n"
            "etag-body-v1";
        }
      } else if (strstr(req, "GET /hist-login ")) {
        resp =
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/html\r\n"
          "Set-Cookie: sess=S1; Path=/\r\n"
          "Cross-Origin-Opener-Policy: same-origin\r\n"
          "Content-Length: 41\r\n"
          "Connection: close\r\n\r\n"
          "<!doctype html><title>in</title><p>hi</p>";
      } else if (strstr(req, "GET /hist-rotate ")) {
        resp =
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/html\r\n"
          "Set-Cookie: sess=S2; Path=/\r\n"
          "Content-Length: 41\r\n"
          "Connection: close\r\n\r\n"
          "<!doctype html><title>ro</title><p>hi</p>";
      } else if (strstr(req, "GET /hist-logout ")) {
        resp =
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/html\r\n"
          "Set-Cookie: sess=; Path=/; Max-Age=0\r\n"
          "Content-Length: 41\r\n"
          "Connection: close\r\n\r\n"
          "<!doctype html><title>by</title><p>hi</p>";
      } else if (strstr(req, "GET /hist-probe ")) {
        resp =
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/html\r\n"
          "Content-Length: 104\r\n"
          "Connection: close\r\n\r\n"
          "<!doctype html><title>pr</title><script>document.cookie='ck=1';document.cookie='ck=; max-age=0'</script>";
      } else if (strstr(req, "GET /side-cookie ")) {
        int has = strstr(req, "\r\nCookie:") || strstr(req, "\r\ncookie:");
        resp = has ?
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/plain\r\n"
          "Set-Cookie: side=1; Path=/\r\n"
          "Content-Length: 10\r\n"
          "Connection: close\r\n\r\n"
          "has-cookie" :
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/plain\r\n"
          "Set-Cookie: side=1; Path=/\r\n"
          "Content-Length: 9\r\n"
          "Connection: close\r\n\r\n"
          "no-cookie";
      } else if (strstr(req, "GET /hist-two-cc ")) {
        resp =
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/html\r\n"
          "Cache-Control: private\r\n"
          "Cache-Control: no-store\r\n"
          "Content-Length: 41\r\n"
          "Connection: close\r\n\r\n"
          "<!doctype html><title>tc</title><p>hi</p>";
      } else if (strstr(req, "GET /hist-flip ")) {
        resp = g_test_http_flips++ == 0 ?
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/html\r\n"
          "Content-Length: 41\r\n"
          "Connection: close\r\n\r\n"
          "<!doctype html><title>f1</title><p>hi</p>" :
          "HTTP/1.1 200 OK\r\n"
          "Content-Type: text/html\r\n"
          "Cache-Control: no-store\r\n"
          "Content-Length: 41\r\n"
          "Connection: close\r\n\r\n"
          "<!doctype html><title>f2</title><p>hi</p>";
      } else if (strstr(req, "GET /pw-login ") || strstr(req, "POST /pw-done ")) {
        static char pw_buf[1024];
        const char *body = strstr(req, "GET /pw-login ") ?
          "<!doctype html><title>login</title>"
          "<form action=\"/pw-done\" method=\"post\"><input id=\"u\" name=\"u\" autocomplete=\"username\">"
          "<input id=\"p\" type=\"password\" name=\"p\"><button id=\"go\">Sign in</button></form>"
          "<form id=\"su\"><input id=\"np\" type=\"password\" autocomplete=\"new-password\"></form>" :
          "<!doctype html><title>done</title><p>signed in</p>";
        snprintf(pw_buf, sizeof pw_buf,
          "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nCache-Control: no-store\r\nContent-Length: %u\r\n"
          "Connection: close\r\n\r\n%s", (unsigned)strlen(body), body);
        resp = pw_buf;
      } else {
        resp =
          "HTTP/1.1 404 Not Found\r\n"
          "Content-Length: 0\r\n"
          "Connection: close\r\n\r\n";
      }
      if (resp) {
        size_t rlen = strlen(resp);
        ssize_t w = send(c, resp, rlen, 0);
        (void)w;
      }
    }
    fv_sock_close(c);
  }
  fv_sock_close(srv);
  return NULL;
}

int32_t fv_storage_test_http_start(int32_t max_reqs) {
  g_test_http_hits = 0;
  g_test_http_flips = 0;
#ifdef _WIN32
  fv_win_wsa_init();
#endif
  int srv = (int)socket(AF_INET, SOCK_STREAM, 0);
  if (srv < 0) return -1;
  int on = 1;
  setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, (const char *)&on, sizeof(on));
  struct sockaddr_in a;
  memset(&a, 0, sizeof(a));
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  a.sin_port = 0;
  if (bind(srv, (struct sockaddr *)&a, sizeof(a)) < 0 || listen(srv, 8) < 0) {
    fv_sock_close(srv);
    return -1;
  }
  socklen_t alen = sizeof(a);
  if (getsockname(srv, (struct sockaddr *)&a, &alen) < 0) {
    fv_sock_close(srv);
    return -1;
  }
  int port = ntohs(a.sin_port);
  FvCacheHttpCfg *cfg = (FvCacheHttpCfg *)malloc(sizeof(FvCacheHttpCfg));
  if (!cfg) { fv_sock_close(srv); return -1; }
  cfg->srv_fd = srv;
  cfg->max_reqs = max_reqs;
  pthread_t tid;
  if (pthread_create(&tid, NULL, fv_cache_http_thread, cfg) != 0) {
    free(cfg);
    fv_sock_close(srv);
    return -1;
  }
  pthread_detach(tid);
  return port;
}

int32_t fv_storage_test_http_hits(void) {
  return g_test_http_hits;
}
