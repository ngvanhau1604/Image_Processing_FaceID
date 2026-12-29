#pragma once
#include <stdint.h>

namespace Transport {
// OV3660: higher quantizer means a smaller JPEG. Keep VGA and change
// compression gradually. Ignore one buffered frame after a register change.
struct CameraRate {
  int quality = 18;
  unsigned fast = 0;
  bool skip = false;

  int target(unsigned bytes, unsigned elapsed, bool failed, bool idle) {
    const int ceiling = idle ? 28 : 22;
    if (skip && quality <= ceiling) { skip = false; return quality; }
    if (quality > ceiling) { fast = 0; return ceiling; }
    if (failed || elapsed >= 900 || bytes > (idle ? 16500U : 21000U)) {
      fast = 0;
      const int next = quality + ((failed || elapsed >= 1300) ? 4 : 2);
      return next < ceiling ? next : ceiling;
    }
    if (elapsed < 450 && bytes < (idle ? 12500U : 17500U)) {
      if (++fast >= 8) {
        fast = 0;
        return quality > 12 ? quality - 2 : 12;
      }
    } else fast = 0;
    return quality;
  }

  void applied(int value) { quality = value; skip = true; }
};

// After a long failed exchange the link has already been idle. Avoid adding
// seconds of backoff to it. Fast failures still have a bounded retry rate.
inline uint32_t retryDelay(unsigned failures, uint32_t spent) {
  const uint32_t period = failures >= 4 ? 1000 : 160U << (failures ? failures-1 : 0);
  return period > spent + 40 ? period - spent : 40;
}
}
