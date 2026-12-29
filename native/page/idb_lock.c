// Cross-platform OS-level process liveness lock helper for IndexedDB cross-tab leases.
// POSIX: open + flock(LOCK_EX | LOCK_NB) + nanosleep.
// Windows: UTF-8 -> UTF-16 CreateFileW/_wunlink + LockFileEx(LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY) + Sleep.

#include "../win_compat.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <sys/file.h>
#include <time.h>
#endif

#ifdef _WIN32
static wchar_t *fv_idb_utf8_to_wide(const char *path, int32_t len) {
  if (!path || len <= 0) return NULL;
  int wlen = MultiByteToWideChar(CP_UTF8, 0, path, (int)len, NULL, 0);
  if (wlen <= 0) return NULL;
  wchar_t *out = (wchar_t *)malloc(((size_t)wlen + 1) * sizeof(wchar_t));
  if (!out) return NULL;
  if (MultiByteToWideChar(CP_UTF8, 0, path, (int)len, out, wlen) != wlen) {
    free(out);
    return NULL;
  }
  out[wlen] = L'\0';
  return out;
}
#else
static char *fv_idb_dup_path(const char *path, int32_t len) {
  if (!path || len <= 0) return NULL;
  char *out = (char *)malloc((size_t)len + 1);
  if (!out) return NULL;
  memcpy(out, path, (size_t)len);
  out[len] = '\0';
  return out;
}
#endif

// Acquires a non-blocking exclusive OS lock on `path` (creating it if needed).
// Returns opaque non-zero handle on success, 0 if currently held (would block), -1 on error.
int64_t fv_idb_lock_try_open(const char *path, int32_t len) {
#ifdef _WIN32
  wchar_t *wp = fv_idb_utf8_to_wide(path, len);
  if (!wp) return -1;
  HANDLE h = CreateFileW(
      wp,
      GENERIC_READ | GENERIC_WRITE,
      FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
      NULL,
      OPEN_ALWAYS,
      FILE_ATTRIBUTE_NORMAL,
      NULL);
  free(wp);
  if (h == INVALID_HANDLE_VALUE) return -1;
  OVERLAPPED ov;
  memset(&ov, 0, sizeof(ov));
  if (!LockFileEx(h, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &ov)) {
    DWORD err = GetLastError();
    CloseHandle(h);
    return (err == ERROR_LOCK_VIOLATION) ? 0 : -1;
  }
  return (int64_t)(intptr_t)h;
#else
  char *p = fv_idb_dup_path(path, len);
  if (!p) return -1;
  int fd = open(p, O_CREAT | O_RDWR, 0600);
  free(p);
  if (fd < 0) return -1;
  (void)fcntl(fd, F_SETFD, FD_CLOEXEC);
  if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
    int e = errno;
    close(fd);
    return (e == EWOULDBLOCK || e == EAGAIN) ? 0 : -1;
  }
  return (int64_t)(fd + 1);
#endif
}

// Probes whether a lock file belonging to another process is unheld (i.e. owner process died).
// Returns 1 if definitely dead (missing file or lock acquired immediately), 0 if alive or uncertain.
int32_t fv_idb_lock_probe_dead(const char *path, int32_t len) {
#ifdef _WIN32
  wchar_t *wp = fv_idb_utf8_to_wide(path, len);
  if (!wp) return 0;
  HANDLE h = CreateFileW(
      wp,
      GENERIC_READ | GENERIC_WRITE,
      FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
      NULL,
      OPEN_EXISTING,
      FILE_ATTRIBUTE_NORMAL,
      NULL);
  free(wp);
  if (h == INVALID_HANDLE_VALUE) {
    DWORD err = GetLastError();
    return (err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND) ? 1 : 0;
  }
  OVERLAPPED ov;
  memset(&ov, 0, sizeof(ov));
  if (LockFileEx(h, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &ov)) {
    UnlockFileEx(h, 0, 1, 0, &ov);
    CloseHandle(h);
    return 1;
  }
  CloseHandle(h);
  return 0;
#else
  char *p = fv_idb_dup_path(path, len);
  if (!p) return 0;
  int fd = open(p, O_RDWR);
  free(p);
  if (fd < 0) {
    return (errno == ENOENT || errno == ENOTDIR) ? 1 : 0;
  }
  (void)fcntl(fd, F_SETFD, FD_CLOEXEC);
  if (flock(fd, LOCK_EX | LOCK_NB) == 0) {
    (void)flock(fd, LOCK_UN);
    close(fd);
    return 1;
  }
  close(fd);
  return 0;
#endif
}

void fv_idb_lock_close(int64_t handle) {
  if (handle <= 0) return;
#ifdef _WIN32
  HANDLE h = (HANDLE)(intptr_t)handle;
  OVERLAPPED ov;
  memset(&ov, 0, sizeof(ov));
  UnlockFileEx(h, 0, 1, 0, &ov);
  CloseHandle(h);
#else
  int fd = (int)(handle - 1);
  (void)flock(fd, LOCK_UN);
  close(fd);
#endif
}

int32_t fv_idb_unlink(const char *path, int32_t len) {
#ifdef _WIN32
  wchar_t *wp = fv_idb_utf8_to_wide(path, len);
  if (!wp) return -1;
  int rc = _wunlink(wp);
  free(wp);
  return (int32_t)rc;
#else
  char *p = fv_idb_dup_path(path, len);
  if (!p) return -1;
  int rc = unlink(p);
  free(p);
  return (int32_t)rc;
#endif
}

void fv_idb_sleep_ms(int32_t ms) {
  if (ms <= 0) return;
#ifdef _WIN32
  Sleep((DWORD)ms);
#else
  struct timespec ts;
  ts.tv_sec = ms / 1000;
  ts.tv_nsec = (long)(ms % 1000) * 1000000L;
  (void)nanosleep(&ts, NULL);
#endif
}

int32_t fv_idb_getpid(void) {
  return (int32_t)getpid();
}

int64_t fv_idb_rand64(void) {
  static uint64_t seq = 0;
#ifdef _WIN32
  uint64_t c = (uint64_t)InterlockedIncrement64((volatile LONG64 *)&seq);
  LARGE_INTEGER qpc;
  QueryPerformanceCounter(&qpc);
  uint64_t x = (uint64_t)qpc.QuadPart ^ ((uint64_t)GetTickCount64() << 17) ^
               ((uint64_t)GetCurrentProcessId() << 32) ^ (c * 0x9e3779b97f4a7c15ULL);
#else
  uint64_t x = 0;
  int fd = open("/dev/urandom", O_RDONLY);
  if (fd >= 0) {
    ssize_t n = read(fd, &x, sizeof(x));
    close(fd);
    if (n == (ssize_t)sizeof(x) && x != 0) {
      return (int64_t)(x & 0x7FFFFFFFFFFFFFFFULL);
    }
  }
  struct timespec ts;
  ts.tv_sec = 0;
  ts.tv_nsec = 0;
  (void)clock_gettime(CLOCK_MONOTONIC, &ts);
  uint64_t c = ++seq;
  x = ((uint64_t)ts.tv_sec << 30) ^ (uint64_t)ts.tv_nsec ^
      ((uint64_t)getpid() << 20) ^ (c * 0x9e3779b97f4a7c15ULL);
#endif
  if (x == 0) x = 1;
  return (int64_t)(x & 0x7FFFFFFFFFFFFFFFULL);
}
