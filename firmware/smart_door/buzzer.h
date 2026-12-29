#pragma once
#include <stdint.h>
#include <string.h>

// Optional, verified active-HIGH driver. PWM is the default once provisioned. No inferred wiring.
#ifndef DOOR_BUZZER_PIN
#define DOOR_BUZZER_PIN (-1)
#endif

#ifndef DOOR_BUZZER_ACTIVE
#define DOOR_BUZZER_ACTIVE 0
#endif

namespace Sound {
struct Note { uint16_t hz, ms; };
struct Pattern { const char* name; Note notes[5]; };
constexpr Pattern patterns[] = {
  {"seen",         {{880,120}}},
  {"retry",        {{660,145},{0,55},{520,190}}},
  {"denied",       {{392,215},{0,85},{330,275}}},
  {"wait",         {{784,95},{0,35},{988,115}}},
  {"tick5",        {{660,130}}},
  {"tick4",        {{740,130}}},
  {"tick3",        {{830,130}}},
  {"tick2",        {{930,130}}},
  {"tick1",        {{1040,130}}},
  {"open",         {{784,110},{0,40},{988,125},{0,40},{1318,450}}},
  {"closing",      {{1568,155},{0,65},{1568,155}}},
  {"begin",        {{1250,70},{0,70},{1250,70}}},
  {"begin_sample", {{1250,70},{0,70},{1250,70},{0,80},{2200,45}}},
  {"sample",       {{2200,45}}},
  {"group",        {{750,220}}},
  {"saved",        {{1100,80},{0,45},{1600,80},{0,45},{2300,130}}},
  {"timeout",      {{650,450}}},
};

// Monotonic, renewable audio lease. This type has no path to the relay.
struct Countdown {
  uint32_t end=0, validUntil=0, afterWait=0;
  int next=0;
  bool armed=false;
  void cancel() { next=0; armed=false; }
  void renew(uint32_t now, int32_t left, int32_t ttl, bool newVisit) {
    if (left<=0 || left>6000 || ttl<=0) { cancel(); return; }
    if (newVisit || !armed || int32_t(now-validUntil)>=0) {
      next=(left+999)/1000;
      if (next>5) next=5;
      afterWait=now+(newVisit ? 270 : 0);
    }
    armed=true;
    end=now+left;
    validUntil=now+(ttl<2200 ? ttl : 2200);
  }
  int poll(uint32_t now, bool connected) {
    if (!armed) return 0;
    if (!connected || int32_t(now-validUntil)>=0) { cancel(); return 0; }
    int32_t left=int32_t(end-now);
    if (int32_t(now-afterWait)<0 || left<=0) return 0;
    // Skip elapsed seconds, including a boundary crossed during acceptance.
    while (next>0 && left<=(next-1)*1000) --next;
    if (next>0 && left<=next*1000) return next--;
    return 0;
  }
};

struct Link {
  bool online=false, alerted=false;
  uint32_t lastGood=0;
  unsigned failures=0;
  bool success(uint32_t now) {
    bool notify=!online;
    online=true; alerted=false; failures=0; lastGood=now;
    return notify;
  }
  bool failure(uint32_t now) {
    if (failures<5) ++failures;
    if (alerted || failures<2 || now-lastGood<(online ? 3500U : 15000U)) return false;
    alerted=true; online=false;
    return true;
  }
  uint32_t retryMs() const { return failures>=4 ? 3000 : 400U << (failures ? failures-1 : 0); }
};

// Remote hints cannot impersonate execution, readiness or a local fault.
inline const Pattern* lookup(const char* name, bool local) {
  // Essential door-interaction cues only. Connection loss never beeps;
  // the web UI shows offline status instead.
  if (!local && (!strcmp(name,"open") || !strcmp(name,"closing") ||
                 !strcmp(name,"ready"))) return nullptr;
  for (const auto& p: patterns) if (!strcmp(p.name,name)) return &p;
  return nullptr;
}
}  // namespace Sound

#ifdef ARDUINO
#include <driver/ledc.h>
namespace Sound {
constexpr int pin = DOOR_BUZZER_PIN;
constexpr bool safePin() {
  if (pin==-1) return true;
  if (!((pin>=4 && pin<=18) || pin==1 || pin==47) || pin==RELAY_PIN) return false;
  for (int cameraPin: CAM_PINS) if (cameraPin==pin) return false;
  return true;
}
static_assert(safePin(), "Unverified, reserved or conflicting buzzer GPIO");

// OV3660 XCLK uses timer 0/channel 0. Never call tone() on a shared timer.
constexpr auto mode=LEDC_LOW_SPEED_MODE;
constexpr auto timerId=LEDC_TIMER_3;
constexpr auto channelId=LEDC_CHANNEL_7;
static QueueHandle_t queue=nullptr;
static Countdown countdown;
static portMUX_TYPE soundMux=portMUX_INITIALIZER_UNLOCKED;

inline void schedule(int32_t left=0, int32_t ttl=0, bool newVisit=false) {
  portENTER_CRITICAL(&soundMux);
  countdown.renew(millis(),left,ttl,newVisit);
  portEXIT_CRITICAL(&soundMux);
}

inline void output(uint16_t hz) {
  if (DOOR_BUZZER_ACTIVE) {
    gpio_set_level(static_cast<gpio_num_t>(pin),hz ? 1 : 0);
  } else if (!hz) {
    ledc_stop(mode,channelId,0);
  } else if (ledc_set_freq(mode,timerId,hz)==ESP_OK) {
    ledc_set_duty(mode,channelId,512);
    ledc_update_duty(mode,channelId);
  }
}

inline void run(void*) {
  const Pattern* p=nullptr;
  while (true) {
    if (!p && xQueueReceive(queue,&p,pdMS_TO_TICKS(20))!=pdTRUE) {
      bool connected=WiFi.status()==WL_CONNECTED;
      portENTER_CRITICAL(&soundMux);
      int beat=countdown.poll(millis(),connected);
      portEXIT_CRITICAL(&soundMux);
      if (!beat) continue;
      const char* ticks[]={"tick1","tick2","tick3","tick4","tick5"};
      p=lookup(ticks[beat-1],true);
    }
    Serial.printf("audio_start=%s at_ms=%lu\n",p->name,(unsigned long)millis());
    const Pattern* next=nullptr;
    for (const auto& note: p->notes) {
      if (!note.ms) break;
      output(note.hz);
      xQueueReceive(queue,&next,pdMS_TO_TICKS(note.ms));
      output(0);
      if (next) break;
    }
    p=next;
  }
}

inline bool setupOutput() {
  if (pin<0) return false;
  if (DOOR_BUZZER_ACTIVE) {
    auto gpio=static_cast<gpio_num_t>(pin);
    return gpio_set_level(gpio,0)==ESP_OK && gpio_set_direction(gpio,GPIO_MODE_OUTPUT)==ESP_OK;
  }
  ledc_timer_config_t timer={};
  timer.speed_mode=mode; timer.timer_num=timerId;
  timer.duty_resolution=LEDC_TIMER_10_BIT;
  timer.freq_hz=1500; timer.clk_cfg=LEDC_AUTO_CLK;
  if (ledc_timer_config(&timer)!=ESP_OK) return false;
  ledc_channel_config_t channel={};
  channel.gpio_num=pin; channel.speed_mode=mode;
  channel.channel=channelId; channel.timer_sel=timerId;
  return ledc_channel_config(&channel)==ESP_OK;
}

inline bool begin() {
  if (!setupOutput()) return false;
  queue=xQueueCreate(1,sizeof(const Pattern*));
  if (!queue) return false;
  if (xTaskCreate(run,"door_audio",4096,nullptr,1,nullptr)!=pdPASS) {
    vQueueDelete(queue); queue=nullptr;
    return false;
  }
  return true;
}

inline void play(const char* name, bool local=true) {
  const auto* p=lookup(name,local);
  if (!p) return;
  if (queue) xQueueOverwrite(queue,&p);
  Serial.printf("cue=%s output=%s\n",p->name,queue ? (DOOR_BUZZER_ACTIVE ? "on_off" : "PWM") : "log_only");
}
}  // namespace Sound
#endif
