// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#import <AppKit/AppKit.h>

// Retain alongside the menu. NSMenu's delegate and action targets are weak.
@interface FydetabBoardControls : NSObject <NSMenuDelegate>
- (instancetype)initWithMenu:(NSMenu *)menu active:(BOOL (^)(void))active;
@end
