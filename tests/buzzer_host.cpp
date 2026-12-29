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
  Sound::Countdown timer;
  timer.renew(100,4400,2200,true);
  assert(timer.poll(1400,true)==0);
  assert(timer.poll(1500,true)==3);
  timer.renew(1900,2600,2100,false);
  assert(timer.poll(2500,true)==2);
  assert(timer.poll(3500,true)==1);
  timer.renew(3550,950,1900,false);
  assert(!timer.poll(3560,true));
  assert(timer.poll(4500,true)==0);
  timer.renew(5000,4000,900,true);
  assert(!timer.poll(6000,true));
  timer.renew(6000,3650,2000,true);
  assert(!timer.poll(6650,false) && !timer.poll(6660,true));
  timer.renew(9000,4100,2000,true);
  timer.cancel();
  assert(!timer.poll(10100,true));
  timer.renew(0xffffff00U,3800,1800,true);
  assert(timer.poll(544,true)==3);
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
