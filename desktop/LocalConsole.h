// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
void FydetabShowLocalConsole(void);
void FydetabCloseLocalConsole(void);

// One bit per event, shared with the desktop diagnostic sender.
enum {
    FyConsoleRequest = 0, FyConsoleConstructed, FyConsoleStarted, FyConsoleOrdered,
    FyConsoleTick, FyConsoleReceived, FyConsoleTextBegin, FyConsoleTextEnd,
    FyConsoleDrawBegin, FyConsoleDrawEnd, FyConsoleDepth8, FyConsoleDepthWide,
    FyConsoleDepthUnknown, FyConsoleFailed, FyConsoleEOF,
};
void FydetabConsoleNote(unsigned stage);
