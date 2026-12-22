#include "../../../native/win_compat.h"
#include <stdint.h>
#include <string.h>

#ifdef _WIN32
#include <wincred.h>
#endif

/* Run the old generic-credential calls against a test-owned service/account target. */
int32_t pion_os_test_legacy_windows_credential(int32_t op, const char *target,
                                                int32_t len, const uint8_t *key) {
#ifdef _WIN32
  WCHAR name[512];
  if (len <= 0) return 0;
  int n = MultiByteToWideChar(CP_UTF8, 0, target, len, name, 511);
  if (n <= 0) return 0;
  name[n] = 0;

  if (op == 0) {
    CREDENTIALW cred = {0};
    cred.Type = CRED_TYPE_GENERIC;
    cred.TargetName = name;
    cred.CredentialBlobSize = 32;
    cred.CredentialBlob = (LPBYTE)key;
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE;
    cred.UserName = L"profile-vault";
    return CredWriteW(&cred, 0) != 0;
  }
  if (op == 1) {
    PCREDENTIALW cred = NULL;
    if (!CredReadW(name, CRED_TYPE_GENERIC, 0, &cred)) return 0;
    int equal = cred->CredentialBlobSize == 32 && memcmp(cred->CredentialBlob, key, 32) == 0;
    CredFree(cred);
    return equal;
  }
  return CredDeleteW(name, CRED_TYPE_GENERIC, 0) || GetLastError() == ERROR_NOT_FOUND;
#else
  (void)op;
  (void)target;
  (void)len;
  (void)key;
  return 0;
#endif
}
