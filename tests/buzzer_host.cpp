// Check cue ownership, duration and link recovery without any GPIO.
#include "../firmware/smart_door/buzzer.h"
#include "../firmware/smart_door/transport.h"
#include <cassert>
#include <cstdio>

int main() {
  for (const auto& p : Sound::patterns) {
    assert(Sound::lookup(p.name, true) == &p);
    unsigned total = 0;
    for (const auto& n : p.notes) {
      assert(n.hz == 0 || (330 <= n.hz && n.hz <= 2400));
      total += n.ms;
    }
    assert(total > 0 && total <= 1200);
  }
  assert(!Sound::lookup("open", false));
  assert(!Sound::lookup("closing", false));
  assert(!Sound::lookup("bogus", true));
  assert(Sound::lookup("wait", false));
  const char* ticks[]={"tick1","tick2","tick3","tick4","tick5"};
  int hz[]={1040,930,830,740,660};
  for (int i=0;i<5;++i) {
    const auto* tick=Sound::lookup(ticks[i],true);
    assert(tick->notes[0].hz==hz[i] && tick->notes[0].ms==130 && !tick->notes[1].ms);
  }
  // Equal rhythm: tick1 sounds at one second left, not as a long final note.
  Sound::Countdown finalSecond;
  finalSecond.renew(0,1001,1900,false);
  assert(finalSecond.poll(0,true)==2);
  assert(!finalSecond.poll(0,true));
  assert(finalSecond.poll(1,true)==1);
  // Advance a simulated clock with sparse replies, including millis wrap.
  for (int start=1;start<=6;++start) {
    Sound::Countdown timer;
    uint32_t base=0xffffff00U;
    int expected=start>5 ? 5 : start;
    for (int i=0;i<=start*1000;i+=20) {
      if (i%1400==0) timer.renew(base+i,start*1000-i,1900,i==0);
      int tick=timer.poll(base+i,true);
      if (tick) { assert(i>=270 && tick==expected); --expected; }
    }
    assert(!expected);
  }
  Sound::Countdown timer;
  timer.renew(100,2980,1900,true);
  assert(timer.poll(380,true)==3);
  assert(timer.poll(1200,true)==2);
  assert(!timer.poll(2750,true));  // expired lease
  timer.renew(5000,3900,1900,true);
  assert(!timer.poll(5500,false) && !timer.poll(5510,true));
  timer.renew(9000,3800,2000,true);
  timer.cancel();
  assert(!timer.poll(10100,true));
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
  Transport::CameraRate rate;
  assert(rate.target(25848, 2657, false, true)==22);
  rate.applied(22);
  assert(rate.target(26000, 2600, false, true)==22); // buffered
  assert(rate.target(26000, 2600, false, true)==26);
  rate.applied(26);
  rate.target(12000, 100, false, true);
  assert(rate.target(26000, 2600, false, true)==28);
  assert(rate.target(18000, 1600, false, false)==22);
  for (int i=0;i<100;i++) {
    int next=rate.target(9500, 180, false, false);
    if (next!=rate.quality) rate.applied(next);
    assert(rate.quality>=12 && rate.quality<=26);
  }
  assert(rate.quality==12);
  assert(Transport::retryDelay(1,2200)==40);
  assert(Transport::retryDelay(5,8207)==40);
  assert(Transport::retryDelay(1,10)==150);
  assert(Transport::retryDelay(5,10)==990);
  std::puts("PASS: JPEG adaptation and transport retry pacing");
  std::puts("PASS: buzzer patterns, local-only cues, network backoff and recovery");
}
