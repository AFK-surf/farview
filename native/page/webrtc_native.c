/*
 * Farview Wave R1: Native WebRTC host UDP, clock, CSPRNG & media capture shim.
 * - Non-blocking POSIX/Win32 UDP socket pool + local IPv4 discovery
 * - Safe OS audio/video/display capture device enumeration & deterministic frame pipeline
 * - DTLS 1.2 + SRTP key export runs in Pion (`pion-packages/dtls`, backed by `crypto_accel`).
 */

#include "webrtc_native.h"
#include "av_macos.h"
#include "audio_out.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "../win_compat.h"
#ifdef _WIN32
#include <bcrypt.h>
#include <iphlpapi.h>
#else
#include <arpa/inet.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <sys/socket.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/random.h>
#endif
#endif

/* --------------------------------------------------------------------------
 * 1. Non-blocking POSIX UDP socket pool
 * -------------------------------------------------------------------------- */

#define MAX_UDP_SLOTS 128

typedef struct {
  int used;
  int fd;
  int32_t port;
} UdpSlot;

static pthread_mutex_t g_udp_mu = PTHREAD_MUTEX_INITIALIZER;
static UdpSlot g_udp_slots[MAX_UDP_SLOTS];

int32_t fv_webrtc_udp_open(int32_t loopback_only) {
  fv_win_wsa_init();
  fv_sock_t s = socket(AF_INET, SOCK_DGRAM, 0);
  if (s == FV_SOCK_INVALID) return -1;
  int fd = fv_sock_to_i32(s);

#ifdef _WIN32
  if (fv_sock_set_nb(fd, 1) < 0) {
    fv_sock_close(fd);
    return -1;
  }
#else
  int flags = fcntl(fd, F_GETFL, 0);
  if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0) {
    close(fd);
    return -1;
  }
#endif

  struct sockaddr_in addr;
  memset(&addr, 0, sizeof(addr));
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = loopback_only ? htonl(INADDR_LOOPBACK) : htonl(INADDR_ANY);
  addr.sin_port = htons(0);

  if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
    fv_sock_close(fd);
    return -1;
  }

  socklen_t alen = sizeof(addr);
  if (getsockname(s, (struct sockaddr *)&addr, &alen) < 0) {
    fv_sock_close(fd);
    return -1;
  }
  int32_t bound_port = (int32_t)ntohs(addr.sin_port);

  pthread_mutex_lock(&g_udp_mu);
  int32_t handle = -1;
  for (int i = 0; i < MAX_UDP_SLOTS; i++) {
    if (!g_udp_slots[i].used) {
      g_udp_slots[i].used = 1;
      g_udp_slots[i].fd = fd;
      g_udp_slots[i].port = bound_port;
      handle = i + 1;
      break;
    }
  }
  pthread_mutex_unlock(&g_udp_mu);

  if (handle < 0) {
    fv_sock_close(fd);
    return -1;
  }
  return handle;
}

int32_t fv_webrtc_udp_port(int32_t handle) {
  if (handle < 1 || handle > MAX_UDP_SLOTS) return -1;
  pthread_mutex_lock(&g_udp_mu);
  int32_t port = g_udp_slots[handle - 1].used ? g_udp_slots[handle - 1].port : -1;
  pthread_mutex_unlock(&g_udp_mu);
  return port;
}

int32_t fv_webrtc_udp_send(int32_t handle, const char *ip, int32_t port,
                           const uint8_t *data, int32_t len) {
  if (handle < 1 || handle > MAX_UDP_SLOTS || !ip || !data) return -1;
  if (port < 1 || port > 65535 || len < 0 || len > 65507) return -1;

  pthread_mutex_lock(&g_udp_mu);
  int fd = g_udp_slots[handle - 1].used ? g_udp_slots[handle - 1].fd : -1;
  pthread_mutex_unlock(&g_udp_mu);
  if (fd < 0) return -1;

  struct sockaddr_in dst;
  memset(&dst, 0, sizeof(dst));
  dst.sin_family = AF_INET;
  dst.sin_port = htons((uint16_t)port);
  if (inet_pton(AF_INET, ip, &dst.sin_addr) != 1) return -1;

#ifdef _WIN32
  int n = sendto(fv_sock_from_i32(fd), (const char *)data, (int)len, 0, (struct sockaddr *)&dst, sizeof(dst));
#else
  ssize_t n = sendto(fd, data, (size_t)len, 0, (struct sockaddr *)&dst, sizeof(dst));
#endif
  if (n < 0) {
    if (fv_sock_wouldblock()) return 0;
    return -1;
  }
  return (int32_t)n;
}

int32_t fv_webrtc_udp_recv(int32_t handle, uint8_t *out_buf, int32_t cap,
                           char *out_ip, int32_t ip_cap, int32_t *out_port) {
  if (handle < 1 || handle > MAX_UDP_SLOTS || !out_buf || cap <= 0) return -1;

  pthread_mutex_lock(&g_udp_mu);
  int fd = g_udp_slots[handle - 1].used ? g_udp_slots[handle - 1].fd : -1;
  pthread_mutex_unlock(&g_udp_mu);
  if (fd < 0) return -1;

  struct sockaddr_in src;
  socklen_t slen = sizeof(src);
  memset(&src, 0, sizeof(src));

#ifdef _WIN32
  int n = recvfrom(fv_sock_from_i32(fd), (char *)out_buf, (int)cap, 0, (struct sockaddr *)&src, &slen);
#else
  ssize_t n = recvfrom(fd, out_buf, (size_t)cap, 0, (struct sockaddr *)&src, &slen);
#endif
  if (n < 0) {
    if (fv_sock_wouldblock()) return 0;
    return -1;
  }

  if (out_ip && ip_cap > 0) {
    char tmp[INET_ADDRSTRLEN];
    if (inet_ntop(AF_INET, &src.sin_addr, tmp, sizeof(tmp))) {
      snprintf(out_ip, (size_t)ip_cap, "%s", tmp);
    } else {
      out_ip[0] = '\0';
    }
  }
  if (out_port) {
    *out_port = (int32_t)ntohs(src.sin_port);
  }
  return (int32_t)n;
}

void fv_webrtc_udp_close(int32_t handle) {
  if (handle < 1 || handle > MAX_UDP_SLOTS) return;
  pthread_mutex_lock(&g_udp_mu);
  int fd = -1;
  if (g_udp_slots[handle - 1].used) {
    fd = g_udp_slots[handle - 1].fd;
    g_udp_slots[handle - 1].used = 0;
    g_udp_slots[handle - 1].fd = -1;
    g_udp_slots[handle - 1].port = 0;
  }
  pthread_mutex_unlock(&g_udp_mu);
  if (fd >= 0) fv_sock_close(fd);
}

int32_t fv_webrtc_udp_active_count(void) {
  pthread_mutex_lock(&g_udp_mu);
  int32_t cnt = 0;
  for (int i = 0; i < MAX_UDP_SLOTS; i++) {
    if (g_udp_slots[i].used) cnt++;
  }
  pthread_mutex_unlock(&g_udp_mu);
  return cnt;
}

int32_t fv_webrtc_udp_wait(int32_t handle_a, int32_t handle_b, int32_t timeout_ms) {
  const int32_t handles[2] = {handle_a, handle_b};
#ifdef _WIN32
  WSAPOLLFD fds[2];
  ULONG count = 0;
  pthread_mutex_lock(&g_udp_mu);
  for (int i = 0; i < 2; i++) {
    int32_t h = handles[i];
    if (h < 1 || h > MAX_UDP_SLOTS || !g_udp_slots[h - 1].used) continue;
    fds[count].fd = fv_sock_from_i32(g_udp_slots[h - 1].fd);
    fds[count].events = POLLIN;
    fds[count].revents = 0;
    count++;
  }
  pthread_mutex_unlock(&g_udp_mu);
  if (count == 0) return -1;
  return (int32_t)WSAPoll(fds, count, timeout_ms < 0 ? 0 : timeout_ms);
#else
  struct pollfd fds[2];
  nfds_t count = 0;
  pthread_mutex_lock(&g_udp_mu);
  for (int i = 0; i < 2; i++) {
    int32_t h = handles[i];
    if (h < 1 || h > MAX_UDP_SLOTS || !g_udp_slots[h - 1].used) continue;
    fds[count].fd = g_udp_slots[h - 1].fd;
    fds[count].events = POLLIN;
    fds[count].revents = 0;
    count++;
  }
  pthread_mutex_unlock(&g_udp_mu);
  if (count == 0) return -1;
  return (int32_t)poll(fds, count, timeout_ms < 0 ? 0 : timeout_ms);
#endif
}

int64_t fv_webrtc_now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

int64_t fv_webrtc_unix_s(void) {
  return (int64_t)time(NULL);
}

int32_t fv_webrtc_local_ips(char *out_buf, int32_t max_len) {
  if (!out_buf || max_len <= 1) return -1;
  out_buf[0] = '\0';

  int32_t pos = 0;
#ifdef _WIN32
  fv_win_wsa_init();
  ULONG buf_len = 16384;
  PIP_ADAPTER_ADDRESSES addrs = (PIP_ADAPTER_ADDRESSES)malloc(buf_len);
  if (addrs && GetAdaptersAddresses(AF_INET, GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER,
                                    NULL, addrs, &buf_len) == ERROR_BUFFER_OVERFLOW) {
    free(addrs);
    addrs = (PIP_ADAPTER_ADDRESSES)malloc(buf_len);
  }
  if (addrs && GetAdaptersAddresses(AF_INET, GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER,
                                    NULL, addrs, &buf_len) == NO_ERROR) {
    for (PIP_ADAPTER_ADDRESSES a = addrs; a; a = a->Next) {
      if (a->OperStatus != IfOperStatusUp || a->IfType == IF_TYPE_SOFTWARE_LOOPBACK) continue;
      for (PIP_ADAPTER_UNICAST_ADDRESS u = a->FirstUnicastAddress; u; u = u->Next) {
        if (!u->Address.lpSockaddr || u->Address.lpSockaddr->sa_family != AF_INET) continue;
        struct sockaddr_in *sin = (struct sockaddr_in *)u->Address.lpSockaddr;
        char ip[INET_ADDRSTRLEN];
        if (!inet_ntop(AF_INET, &sin->sin_addr, ip, sizeof(ip))) continue;
        if (strncmp(ip, "169.254.", 8) == 0 || strcmp(ip, "127.0.0.1") == 0) continue;
        int need = (pos > 0 ? 1 : 0) + (int)strlen(ip);
        if (pos + need + 1 >= max_len) break;
        if (pos > 0) out_buf[pos++] = ',';
        memcpy(out_buf + pos, ip, strlen(ip));
        pos += (int32_t)strlen(ip);
        out_buf[pos] = '\0';
      }
    }
  }
  free(addrs);
#else
  struct ifaddrs *ifas = NULL;
  if (getifaddrs(&ifas) == 0 && ifas) {
    for (struct ifaddrs *ifa = ifas; ifa; ifa = ifa->ifa_next) {
      if (!ifa->ifa_addr || ifa->ifa_addr->sa_family != AF_INET) continue;
      if (!(ifa->ifa_flags & IFF_UP)) continue;
      if (ifa->ifa_flags & IFF_LOOPBACK) continue;
      struct sockaddr_in *sin = (struct sockaddr_in *)ifa->ifa_addr;
      char ip[INET_ADDRSTRLEN];
      if (!inet_ntop(AF_INET, &sin->sin_addr, ip, sizeof(ip))) continue;
      if (strncmp(ip, "169.254.", 8) == 0) continue; /* skip link-local */
      int need = (pos > 0 ? 1 : 0) + (int)strlen(ip);
      if (pos + need + 1 >= max_len) break;
      if (pos > 0) out_buf[pos++] = ',';
      memcpy(out_buf + pos, ip, strlen(ip));
      pos += (int32_t)strlen(ip);
      out_buf[pos] = '\0';
    }
    freeifaddrs(ifas);
  }
#endif

  if (pos == 0) {
    const char *fb = "127.0.0.1";
    int n = (int)strlen(fb);
    if (n >= max_len) return -1;
    memcpy(out_buf, fb, (size_t)n + 1);
    pos = n;
  }
  return pos;
}

/* --------------------------------------------------------------------------
 * 2. Real OS Audio / Video / Screen Capture Device Enumeration & Frame Source
 *    (macOS AVFoundation / CoreAudio / CoreGraphics via dlopen + explicit fallback)
 * -------------------------------------------------------------------------- */

#define MAX_CAPTURE_SLOTS 64

typedef struct {
  int used;
  int32_t kind;
  int32_t width;
  int32_t height;
  int32_t mode;
  int32_t reason;
  uint32_t seq;
  FvMacCapture *mac_cap;
} CaptureSlot;

static pthread_mutex_t g_cap_mu = PTHREAD_MUTEX_INITIALIZER;
static CaptureSlot g_cap_slots[MAX_CAPTURE_SLOTS];

int32_t fv_capture_enumerate_devices(char *out_buf, int32_t cap) {
  return fv_av_macos_enumerate_devices(out_buf, cap, NULL);
}

int32_t fv_capture_device_summary(char *out_buf, int32_t cap) {
  if (!out_buf || cap <= 1) return -1;
  char tmp[4096];
  FvAvDeviceSummary s;
  memset(&s, 0, sizeof(s));
  fv_av_macos_enumerate_devices(tmp, (int32_t)sizeof(tmp), &s);
  int n = snprintf(
      out_buf, (size_t)cap,
      "avf=%d coreaudio=%d coregraphics=%d sck=%d real_cameras=%d real_mics=%d "
      "real_speakers=%d cam_auth=%d mic_auth=%d screen_tcc=%d",
      s.avfoundation_loaded, s.coreaudio_loaded, s.coregraphics_loaded,
      s.screencapturekit_loaded, s.real_cameras, s.real_mics, s.real_speakers,
      s.cam_auth_status, s.mic_auth_status, s.screen_tcc_granted);
  if (n < 0) return -1;
  if (n >= cap) n = cap - 1;
  return (int32_t)n;
}

int32_t fv_capture_open_ex(int32_t kind, int32_t width, int32_t height, int32_t flags) {
  if (kind < FV_CAPTURE_AUDIO || kind > FV_CAPTURE_SCREEN) return -1;
  if (kind == FV_CAPTURE_AUDIO) {
    width = 48000;
    height = 1;
  } else {
    if (width <= 0 || width > 3840) width = 320;
    if (height <= 0 || height > 2160) height = 240;
  }

  int32_t mode = FV_CAP_MODE_FALLBACK;
  int32_t reason = FV_CAP_REASON_OK;
  FvMacCapture *mc = fv_av_macos_capture_open(kind, width, height, &mode, &reason);
  if (!mc && (flags & FV_CAP_FLAG_STRICT)) {
    if (reason == FV_CAP_REASON_PERMISSION_DENIED || reason == FV_CAP_REASON_TCC_NOT_DETERMINED) {
      return -2; /* explicit permission error */
    }
    if (reason == FV_CAP_REASON_NO_DEVICE) {
      return -3; /* explicit no-device error */
    }
    return -1;
  }

  pthread_mutex_lock(&g_cap_mu);
  int32_t handle = -1;
  for (int i = 0; i < MAX_CAPTURE_SLOTS; i++) {
    if (!g_cap_slots[i].used) {
      g_cap_slots[i].used = 1;
      g_cap_slots[i].kind = kind;
      g_cap_slots[i].width = width;
      g_cap_slots[i].height = height;
      g_cap_slots[i].mode = mc ? mode : FV_CAP_MODE_FALLBACK;
      g_cap_slots[i].reason = mc ? FV_CAP_REASON_OK : reason;
      g_cap_slots[i].seq = 0;
      g_cap_slots[i].mac_cap = mc;
      handle = i + 1;
      break;
    }
  }
  pthread_mutex_unlock(&g_cap_mu);

  if (handle < 0 && mc) {
    fv_av_macos_capture_close(mc);
  }
  return handle;
}

int32_t fv_capture_open(int32_t kind, int32_t width, int32_t height) {
  return fv_capture_open_ex(kind, width, height, FV_CAP_FLAG_ALLOW_FALLBACK);
}

int32_t fv_capture_status(int32_t handle, char *out_buf, int32_t cap) {
  if (handle < 1 || handle > MAX_CAPTURE_SLOTS || !out_buf || cap <= 1) return -1;
  pthread_mutex_lock(&g_cap_mu);
  if (!g_cap_slots[handle - 1].used) {
    pthread_mutex_unlock(&g_cap_mu);
    return -1;
  }
  int32_t mode = g_cap_slots[handle - 1].mode;
  int32_t reason = g_cap_slots[handle - 1].reason;
  int32_t kind = g_cap_slots[handle - 1].kind;
  uint32_t seq = g_cap_slots[handle - 1].seq;
  pthread_mutex_unlock(&g_cap_mu);

  int n = snprintf(out_buf, (size_t)cap, "kind=%d mode=%s reason=%s seq=%u",
                   kind, fv_cap_mode_name(mode), fv_cap_reason_name(reason), seq);
  if (n < 0) return -1;
  if (n >= cap) n = cap - 1;
  return (int32_t)n;
}

int32_t fv_capture_read_frame(int32_t handle, uint8_t *out_buf, int32_t cap) {
  if (handle < 1 || handle > MAX_CAPTURE_SLOTS || !out_buf || cap <= 0) return -1;

  pthread_mutex_lock(&g_cap_mu);
  if (!g_cap_slots[handle - 1].used) {
    pthread_mutex_unlock(&g_cap_mu);
    return -1;
  }
  int32_t kind = g_cap_slots[handle - 1].kind;
  int32_t w = g_cap_slots[handle - 1].width;
  int32_t h = g_cap_slots[handle - 1].height;
  uint32_t seq = g_cap_slots[handle - 1].seq++;
  FvMacCapture *mc = g_cap_slots[handle - 1].mac_cap;
  pthread_mutex_unlock(&g_cap_mu);

  /* Try real hardware capture first when active */
  if (mc) {
    int32_t got = fv_av_macos_capture_read_frame(mc, out_buf, cap);
    if (got > 0) {
      return got;
    }
  }

  /* Explicit fallback frame (reason recorded in slot->reason, never masquerades as real HW) */
  if (kind == FV_CAPTURE_AUDIO) {
    /* 20ms @ 48kHz mono s16le = 960 samples = 1920 bytes, 440Hz sine wave */
    int32_t nbytes = 1920;
    if (nbytes > cap) nbytes = cap & ~1;
    int32_t nsamples = nbytes / 2;
    double phase0 = (double)(seq * 960u) * (2.0 * 3.14159265358979323846 * 440.0 / 48000.0);
    double step = 2.0 * 3.14159265358979323846 * 440.0 / 48000.0;
    for (int32_t i = 0; i < nsamples; i++) {
      int16_t s = (int16_t)(sin(phase0 + (double)i * step) * 12000.0);
      out_buf[i * 2] = (uint8_t)(s & 0xFF);
      out_buf[i * 2 + 1] = (uint8_t)((s >> 8) & 0xFF);
    }
    return nbytes;
  }

  /* Video or Screen fallback: RGBA deterministic test pattern */
  int64_t total64 = (int64_t)w * (int64_t)h * 4;
  int32_t nbytes = (total64 > cap) ? (cap & ~3) : (int32_t)total64;
  uint8_t base_r = (kind == FV_CAPTURE_SCREEN) ? 32 : 64;
  uint8_t base_g = (kind == FV_CAPTURE_SCREEN) ? 96 : 128;
  uint8_t base_b = (uint8_t)((seq * 17u) & 0xFFu);
  int32_t npix = nbytes / 4;
  for (int32_t i = 0; i < npix; i++) {
    out_buf[i * 4 + 0] = (uint8_t)(base_r + ((i + (int32_t)seq) & 0x3F));
    out_buf[i * 4 + 1] = base_g;
    out_buf[i * 4 + 2] = base_b;
    out_buf[i * 4 + 3] = 255;
  }
  return nbytes;
}

void fv_capture_close(int32_t handle) {
  if (handle < 1 || handle > MAX_CAPTURE_SLOTS) return;
  FvMacCapture *mc = NULL;
  pthread_mutex_lock(&g_cap_mu);
  if (g_cap_slots[handle - 1].used) {
    mc = g_cap_slots[handle - 1].mac_cap;
    memset(&g_cap_slots[handle - 1], 0, sizeof(CaptureSlot));
  }
  pthread_mutex_unlock(&g_cap_mu);
  if (mc) {
    fv_av_macos_capture_close(mc);
  }
}

int32_t fv_capture_active_count(void) {
  pthread_mutex_lock(&g_cap_mu);
  int32_t cnt = 0;
  for (int i = 0; i < MAX_CAPTURE_SLOTS; i++) {
    if (g_cap_slots[i].used) cnt++;
  }
  pthread_mutex_unlock(&g_cap_mu);
  return cnt;
}

int32_t fv_webrtc_audio_out_open(int32_t sample_rate, int32_t channels, int32_t flags) {
  return fv_audio_out_open(sample_rate, channels, FV_AUDIO_FMT_S16, flags);
}

int32_t fv_webrtc_audio_out_write(int32_t handle, const uint8_t *pcm, int32_t len) {
  return fv_audio_out_write(handle, pcm, len);
}

void fv_webrtc_audio_out_close(int32_t handle) {
  fv_audio_out_close(handle);
}

int32_t fv_webrtc_random_bytes(uint8_t *out_buf, int32_t len) {
  if (!out_buf || len <= 0 || len > 65536) return -1;
#ifdef _WIN32
  return BCryptGenRandom(NULL, (PUCHAR)out_buf, (ULONG)len, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0 ? len : -1;
#elif defined(__APPLE__)
  arc4random_buf(out_buf, (size_t)len);
  return len;
#else
  int32_t off = 0;
  while (off < len) {
    ssize_t r = getrandom(out_buf + off, (size_t)(len - off), 0);
    if (r <= 0) {
      if (r < 0 && errno == EINTR) continue;
      return -1;
    }
    off += (int32_t)r;
  }
  return len;
#endif
}
