#include "../../../native/page/webrtc_native.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static char *dup_cstr(const void *p, int32_t len) {
  if (len <= 0 || !p) {
    char *s = (char *)malloc(1);
    if (s) s[0] = '\0';
    return s;
  }
  char *s = (char *)malloc((size_t)len + 1);
  if (!s) return NULL;
  memcpy(s, p, (size_t)len);
  s[len] = '\0';
  return s;
}

int32_t pion_webrtc_udp_open(int32_t loopback_only) {
  return fv_webrtc_udp_open(loopback_only);
}

int32_t pion_webrtc_udp_port(int32_t handle) {
  return fv_webrtc_udp_port(handle);
}

int32_t pion_webrtc_udp_send(int32_t handle, const void *ip, int32_t ip_len,
                             int32_t port, const void *data, int32_t len) {
  char *ip_s = dup_cstr(ip, ip_len);
  if (!ip_s) return -1;
  int32_t n = fv_webrtc_udp_send(handle, ip_s, port, (const uint8_t *)data, len);
  free(ip_s);
  return n;
}

int32_t pion_webrtc_udp_recv(int32_t handle, void *out_buf, int32_t cap,
                             void *out_ip_buf, int32_t ip_cap, void *out_meta_i32) {
  int32_t port = 0;
  char *ip_buf = (char *)out_ip_buf;
  if (ip_buf && ip_cap > 0) ip_buf[0] = '\0';
  int32_t n = fv_webrtc_udp_recv(handle, (uint8_t *)out_buf, cap, ip_buf, ip_cap, &port);
  if (out_meta_i32) {
    int32_t *meta = (int32_t *)out_meta_i32;
    meta[0] = (n > 0 && ip_buf) ? (int32_t)strlen(ip_buf) : 0;
    meta[1] = (n > 0) ? port : 0;
  }
  return n;
}

void pion_webrtc_udp_close(int32_t handle) {
  fv_webrtc_udp_close(handle);
}

int32_t pion_webrtc_udp_active_count(void) {
  return fv_webrtc_udp_active_count();
}

int32_t pion_webrtc_udp_wait(int32_t handle_a, int32_t handle_b, int32_t timeout_ms) {
  return fv_webrtc_udp_wait(handle_a, handle_b, timeout_ms);
}

int64_t pion_webrtc_now_ms(void) {
  return fv_webrtc_now_ms();
}

int64_t pion_webrtc_unix_s(void) {
  return fv_webrtc_unix_s();
}

int32_t pion_webrtc_local_ips(void *out_buf, int32_t cap) {
  return fv_webrtc_local_ips((char *)out_buf, cap);
}

int32_t pion_capture_enumerate_devices(void *out_buf, int32_t cap) {
  return fv_capture_enumerate_devices((char *)out_buf, cap);
}

int32_t pion_capture_device_summary(void *out_buf, int32_t cap) {
  return fv_capture_device_summary((char *)out_buf, cap);
}

int32_t pion_capture_open(int32_t kind, int32_t width, int32_t height) {
  return fv_capture_open(kind, width, height);
}

int32_t pion_capture_open_ex(int32_t kind, int32_t width, int32_t height, int32_t flags) {
  return fv_capture_open_ex(kind, width, height, flags);
}

int32_t pion_capture_read_frame(int32_t handle, void *out_buf, int32_t cap) {
  return fv_capture_read_frame(handle, (uint8_t *)out_buf, cap);
}

int32_t pion_capture_status(int32_t handle, void *out_buf, int32_t cap) {
  return fv_capture_status(handle, (char *)out_buf, cap);
}

void pion_capture_close(int32_t handle) {
  fv_capture_close(handle);
}

int32_t pion_capture_active_count(void) {
  return fv_capture_active_count();
}

int32_t pion_webrtc_audio_out_open(int32_t sample_rate, int32_t channels, int32_t flags) {
  return fv_webrtc_audio_out_open(sample_rate, channels, flags);
}

int32_t pion_webrtc_audio_out_write(int32_t handle, const void *pcm, int32_t len) {
  return fv_webrtc_audio_out_write(handle, (const uint8_t *)pcm, len);
}

void pion_webrtc_audio_out_close(int32_t handle) {
  fv_webrtc_audio_out_close(handle);
}

int32_t pion_webrtc_random_bytes(void *out_buf, int32_t len) {
  return fv_webrtc_random_bytes((uint8_t *)out_buf, len);
}
