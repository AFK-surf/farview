#ifndef FV_CDP_WS_H
#define FV_CDP_WS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Bind 127.0.0.1:<port> (zero picks an ephemeral port). */
int32_t fv_cdp_listen(int32_t port);
int32_t fv_cdp_port(int32_t handle);
void fv_cdp_accept(int32_t handle);
int32_t fv_cdp_client_at(int32_t handle, int32_t slot);

/* Read ready bytes: positive count, 0 would block, -1 closed or invalid. */
int32_t fv_cdp_recv(int32_t handle, int32_t id, void *data, int32_t cap);

/* Write both buffers atomically relative to other writers on the same socket. */
int32_t fv_cdp_write(int32_t handle, int32_t id, const void *head, int32_t head_len,
                     const void *payload, int32_t payload_len);
void fv_cdp_drop(int32_t handle, int32_t id);
void fv_cdp_close(int32_t handle);
int32_t fv_cdp_active_count(void);

/* Loopback TCP client helpers for real E2E tests (127.0.0.1 only). */
int32_t fv_cdp_client_connect(int32_t port);
int32_t fv_cdp_client_send_raw(int32_t fd, const void *data, int32_t len);
int32_t fv_cdp_client_recv_raw(int32_t fd, void *out_buf, int32_t cap, int32_t timeout_ms);
void    fv_cdp_client_close(int32_t fd);

#ifdef __cplusplus
}
#endif

#endif /* FV_CDP_WS_H */
