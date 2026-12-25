#ifndef FV_WEBRTC_NATIVE_H
#define FV_WEBRTC_NATIVE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* --- Non-blocking POSIX UDP socket pool & local IP discovery --- */

int32_t fv_webrtc_udp_open(int32_t loopback_only);
int32_t fv_webrtc_udp_port(int32_t handle);
int32_t fv_webrtc_udp_send(int32_t handle, const char *ip, int32_t port,
                           const uint8_t *data, int32_t len);
int32_t fv_webrtc_udp_recv(int32_t handle, uint8_t *out_buf, int32_t cap,
                           char *out_ip, int32_t ip_cap, int32_t *out_port);
void fv_webrtc_udp_close(int32_t handle);
int32_t fv_webrtc_udp_active_count(void);
/* Block until either socket (0 = none) is readable or timeout_ms passes; > 0 when one is readable. */
int32_t fv_webrtc_udp_wait(int32_t handle_a, int32_t handle_b, int32_t timeout_ms);
int64_t fv_webrtc_now_ms(void); /* monotonic */
int64_t fv_webrtc_unix_s(void); /* wall-clock Unix epoch seconds */
int32_t fv_webrtc_local_ips(char *out_buf, int32_t max_len);

/* --- OS audio/video/display capture device enumeration & frame pipeline --- */

#define FV_CAPTURE_AUDIO  0
#define FV_CAPTURE_VIDEO  1
#define FV_CAPTURE_SCREEN 2

int32_t fv_capture_enumerate_devices(char *out_buf, int32_t cap);
int32_t fv_capture_device_summary(char *out_buf, int32_t cap);
int32_t fv_capture_open(int32_t kind, int32_t width, int32_t height);
int32_t fv_capture_open_ex(int32_t kind, int32_t width, int32_t height, int32_t flags);
int32_t fv_capture_read_frame(int32_t handle, uint8_t *out_buf, int32_t cap);
int32_t fv_capture_status(int32_t handle, char *out_buf, int32_t cap);
void fv_capture_close(int32_t handle);
int32_t fv_capture_active_count(void);

/* --- Shared real-time audio output hook for WebRTC remote audio tracks --- */
int32_t fv_webrtc_audio_out_open(int32_t sample_rate, int32_t channels, int32_t flags);
int32_t fv_webrtc_audio_out_write(int32_t handle, const uint8_t *pcm, int32_t len);
void fv_webrtc_audio_out_close(int32_t handle);

/* --- Cryptographic random bytes (OS CSPRNG) --- */
int32_t fv_webrtc_random_bytes(uint8_t *out_buf, int32_t len);

#ifdef __cplusplus
}
#endif

#endif /* FV_WEBRTC_NATIVE_H */
