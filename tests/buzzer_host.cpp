// Check cue ownership, duration and link recovery without any GPIO.
#include "../firmware/smart_door/buzzer.h"
#include <cassert>
#include <cstdio>

int main() {
  for (const auto& p : Sound::patterns) {
    assert(Sound::lookup(p.name, true) == &p);
    unsigned total = 0;
    for (const auto& n : p.notes) {
      assert(n.hz == 0 || (500 <= n.hz && n.hz <= 2400));
      total += n.ms;
    }
    assert(total > 0 && total <= 500);
  }
  assert(!Sound::lookup("open", false));
  assert(!Sound::lookup("closing", false));
  assert(!Sound::lookup("bogus", true));
  assert(Sound::lookup("wait", false));
  assert(Sound::lookup("tick3",false)->notes[0].hz == Sound::lookup("tick2",false)->notes[0].hz);
  assert(Sound::lookup("tick1",false)->notes[0].hz > Sound::lookup("tick2",false)->notes[0].hz);
  assert(Sound::lookup("wait",false)->notes[2].ms > 0);
  Sound::Link link;
  assert(!link.failure(1000));
  assert(!link.failure(2000));
  assert(link.success(4000));
  assert(!link.success(4300));
  assert(!link.failure(4800));
  assert(link.failure(8200));
  for (unsigned i = 0; i < 12; ++i) {
    assert(!link.failure(12000 + 3000*i));
    assert(link.retryMs() <= 3000);
  }
  assert(link.success(51000));
  assert(!link.success(52000));
  std::puts("PASS: buzzer patterns, local-only cues, network backoff and recovery");
}
