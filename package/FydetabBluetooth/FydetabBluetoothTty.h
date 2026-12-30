// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
int fyde_bt_tty_start(void);
void fyde_bt_tty_stop(void);
// Each callback tries one byte without sleeping or taking a lock. Positive
// means success, zero requests a later poll, negative is a terminal error.
int fyde_bt_tty_pump(void *port, int (*send)(void *, uint8_t), int (*receive)(void *, uint8_t *));
#ifdef __cplusplus
}
#endif
