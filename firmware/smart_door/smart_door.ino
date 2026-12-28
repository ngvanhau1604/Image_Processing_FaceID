#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <esp_camera.h>
#include <esp_random.h>
#include <esp_timer.h>
#include <mbedtls/md.h>
#include <driver/gpio.h>
#include <sys/time.h>
#if __has_include("private_config.h")
#include "private_config.h"
#else
#include "defaults.h"
#endif

#include "buzzer.h"
Sound::Link linkState;
esp_timer_handle_t closingCue = nullptr;
uint32_t nextStopRetry = 0;
bool stopReported = false;

struct Ticket { String request, nonce, binding; int64_t sent; };
const char* VERIFY = "/api/v1/access/verify";
const char* ACK = "/api/v1/access/ack";
constexpr int PULSE_MS = 2000;
constexpr uint32_t WINDOW_MS = 6500;
constexpr uint32_t REMIND_MS = PULSE_MS - 350;
static_assert(PULSE_MS>350, "Invalid reminder timing");
static_assert(PULSE_MS > 0 && PULSE_MS < 5000, "Unsupported demo pulse");
// No automatic looping on the physical output. Additional local bench interlock.
constexpr uint32_t MIN_OFF_MS = 10000;
constexpr uint32_t TIMER_GUARD_US = 10000;
WiFiClientSecure tls;
HTTPClient http;
String activeRequest;
uint32_t pulseBegan = 0;
String bootId;
String previousFrame;  // Cleared on any break in the verified capture stream.
uint8_t keyBytes[32];
esp_timer_handle_t cutOff = nullptr;
volatile uint32_t stoppedAt = 0;
volatile bool stopped = true;
volatile bool relayFault = false;
bool hasPulsed = false;
portMUX_TYPE relayMux = portMUX_INITIALIZER_UNLOCKED;
bool ready = false;
const char* idleReason = "setup pending";
bool networkReady = false;
bool clockReported = false;
uint32_t lastWaitLog = 0;

void reportWait(const char* message) {
  uint32_t now=millis();
  if (now-lastWaitLog>=5000) {
    Serial.println(message);
    lastWaitLog=now;
  }
}

String hexBytes(const uint8_t* bytes, size_t count) {
  static const char digits[] = "0123456789abcdef";
  String out;
  out.reserve(count * 2);
  for (size_t i = 0; i < count; ++i) { out += digits[bytes[i] >> 4]; out += digits[bytes[i] & 15]; }
  return out;
}

String randomId() {
  uint8_t bytes[16];
  esp_fill_random(bytes, sizeof(bytes));
  return hexBytes(bytes, sizeof(bytes));
}

int64_t utcMs() {
  timeval tv;
  gettimeofday(&tv, nullptr);
  return int64_t(tv.tv_sec)*1000 + tv.tv_usec/1000;
}

Ticket makeTicket() {
  Ticket t;
  t.request = randomId(); t.nonce = randomId(); t.sent = utcMs();
  t.binding = String(DEVICE_ID)+"\n"+bootId+"\n"+t.request+"\n"+t.nonce+"\n"+String(t.sent);
  return t;
}

String digest(const uint8_t* data, size_t len, bool keyed) {
  const auto* md = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  uint8_t out[32];
  int rc = keyed ? mbedtls_md_hmac(md,keyBytes,sizeof(keyBytes),data,len,out) : mbedtls_md(md,data,len,out);
  return rc == 0 ? hexBytes(out,sizeof(out)) : String();
}

String signText(const String& text) {
  return digest(reinterpret_cast<const uint8_t*>(text.c_str()), text.length(), true);
}

bool sameSignature(const String& a, const String& b) {
  if (a.length()!=64 || b.length()!=64) return false;
  uint8_t diff = 0;
  for (size_t i=0; i<64; ++i) diff |= a[i]^b[i];
  return diff==0;
}

bool post(const char* path, const Ticket& t, uint8_t* data, size_t len, String& reply) {
  http.setReuse(true);
  http.setTimeout(4500); http.setConnectTimeout(2200);
  String bodyHash = digest(data,len,false);
  if (bodyHash.isEmpty()) return false;
  String signature = signText(String("v1\n")+path+"\n"+t.binding+"\n"+bodyHash);
  if (signature.isEmpty() || !http.begin(tls,String(BASE_URL)+path)) return false;
  http.addHeader("Content-Type",strcmp(path,VERIFY)==0 ? "image/jpeg" : "text/plain");
  if (!strcmp(path,VERIFY)) {
    http.addHeader("X-Door-Feedback","1");
    http.addHeader("X-Door-Previous",previousFrame.isEmpty() ? String("reset") : previousFrame);
    if (RELAY_PIN<0) http.addHeader("X-Door-Output","disabled");
  }
  http.addHeader("X-Device",DEVICE_ID); http.addHeader("X-Boot",bootId);
  http.addHeader("X-Request",t.request); http.addHeader("X-Nonce",t.nonce);
  http.addHeader("X-Sent",String(t.sent)); http.addHeader("X-Signature",signature);
  int status=http.POST(data,len);
  bool ok=status==200 && http.getSize()>0 && http.getSize()<512;
  if (!ok) Serial.printf("HTTPS path=%s status=%d response_bytes=%d\n",path,status,http.getSize());
  if (ok) reply=http.getString();
  http.end();
  if (!ok) tls.stop();
  return ok;
}

bool verifyReply(const String& reply, const Ticket& t, uint32_t started, String& decision, String& reason, int64_t& expires) {
  String fields[5];
  int pos=0;
  for (int i=0;i<4;++i) {
    int sep=reply.indexOf('\n',pos);
    if (sep<pos) return false;
    fields[i]=reply.substring(pos,sep); pos=sep+1;
  }
  fields[4]=reply.substring(pos);
  bool grant = fields[0]=="GRANTED";
  if (!grant && fields[0]!="DENIED" && fields[0]!="ERROR") return false;
  if (fields[3]!=String(grant ? PULSE_MS : 0) || fields[2].length()!=13) return false;
  for (char c : fields[2]) if (c<'0'||c>'9') return false;
  expires=strtoll(fields[2].c_str(),nullptr,10);
  String expected=signText("reply\n"+t.binding+"\n"+reply.substring(0,pos-1));
  if (!sameSignature(fields[4],expected) || utcMs()>=expires || expires>t.sent+WINDOW_MS || millis()-started>WINDOW_MS) return false;
  decision=fields[0]; reason=fields[1];
  return true;
}

void turnOff(void*) {
  portENTER_CRITICAL(&relayMux);
  bool ok=RELAY_PIN<0 || gpio_set_level(static_cast<gpio_num_t>(RELAY_PIN),!RELAY_ACTIVE_HIGH)==ESP_OK;
  if (!ok) relayFault=true;  // Never report a successful stop on a failed write.
  stoppedAt=millis();
  stopped=ok;
  portEXIT_CRITICAL(&relayMux);
}

bool acknowledge(const String& target,const char* state,uint32_t elapsed) {
  String body=target+"\n"+state+"\n"+String(elapsed), reply;
  for (int i=0;i<2 && WiFi.status()==WL_CONNECTED;++i) {
    if (post(ACK,makeTicket(),reinterpret_cast<uint8_t*>(body.begin()),body.length(),reply)) return true;
  }
  return false;
}

void closingReminder(void*) {
  // The shared ESP timer task must never wait for Serial, audio or the network.
  if (!stopped && Sound::queue && millis()-pulseBegan<PULSE_MS-120) {
    const auto* cue=Sound::lookup("closing",true);
    xQueueOverwrite(Sound::queue,&cue);
  }
}

void pulse(const String& target, int64_t expires) {
  if (RELAY_PIN<0 || relayFault || !cutOff || !stopped || !activeRequest.isEmpty() || utcMs()>=expires) return;
  if (hasPulsed && millis()-stoppedAt < MIN_OFF_MS) {
    Serial.println("Relay inhibited: minimum off time");
    return;
  }
  uint32_t began=millis();
  pulseBegan=began;
  stopped=false;
  if (esp_timer_start_once(cutOff,PULSE_MS*1000ULL-TIMER_GUARD_US)!=ESP_OK) { relayFault=true; turnOff(nullptr); return; }
  portENTER_CRITICAL(&relayMux);
  bool energized = !stopped && millis()-began < PULSE_MS-TIMER_GUARD_US/1000;
  if (energized) energized=gpio_set_level(static_cast<gpio_num_t>(RELAY_PIN),RELAY_ACTIVE_HIGH)==ESP_OK;
  portEXIT_CRITICAL(&relayMux);
  if (!energized) {
    relayFault=true;
    turnOff(nullptr);
    return;
  }
  hasPulsed=true;
  activeRequest=target;
  stopReported=false;
  if (!stopped && !relayFault) Sound::play("open");
  if (closingCue && Sound::queue) esp_timer_start_once(closingCue,REMIND_MS*1000ULL);
  acknowledge(target,"started",0);
}

// Network delays must never postpone the local cut-off or pause capture for a pulse.
void reportStopped() {
  if (relayFault || activeRequest.isEmpty() || !stopped) return;
  if (stopReported && int32_t(millis()-nextStopRetry)<0) return;
  uint32_t elapsed=stoppedAt-pulseBegan;
  Serial.printf("request=%s pulse_ms=%lu\n",activeRequest.c_str(),(unsigned long)elapsed);
  if (elapsed>PULSE_MS) {
    ready=false;
    idleReason="Relay disabled: timer overrun";
  }
  if (acknowledge(activeRequest,"stopped",elapsed)) {
    activeRequest="";
  } else {
    stopReported=true;
    nextStopRetry=millis()+3000;
  }
}

bool initCamera() {
  if (!CAMERA_CONFIGURED || !psramFound()) return false;
  camera_config_t c={};
  c.pin_d0=CAM_PINS[0]; c.pin_d1=CAM_PINS[1]; c.pin_d2=CAM_PINS[2]; c.pin_d3=CAM_PINS[3];
  c.pin_d4=CAM_PINS[4]; c.pin_d5=CAM_PINS[5]; c.pin_d6=CAM_PINS[6]; c.pin_d7=CAM_PINS[7];
  c.pin_xclk=CAM_PINS[8]; c.pin_pclk=CAM_PINS[9]; c.pin_vsync=CAM_PINS[10]; c.pin_href=CAM_PINS[11];
  c.pin_sccb_sda=CAM_PINS[12]; c.pin_sccb_scl=CAM_PINS[13]; c.pin_pwdn=CAM_PINS[14]; c.pin_reset=CAM_PINS[15];
  c.ledc_timer=LEDC_TIMER_0; c.ledc_channel=LEDC_CHANNEL_0; c.xclk_freq_hz=20000000;
  c.pixel_format=PIXFORMAT_JPEG; c.frame_size=FRAMESIZE_VGA; c.jpeg_quality=12;
  c.fb_count=1; c.fb_location=CAMERA_FB_IN_PSRAM; c.grab_mode=CAMERA_GRAB_WHEN_EMPTY;
  if (esp_camera_init(&c)!=ESP_OK) return false;
  auto* sensor=esp_camera_sensor_get();
  if (!sensor || sensor->id.PID!=OV3660_PID) return false;
  // Rotate the existing OV3660 orientation by 180 degrees at the sensor.
  // Invert both axes so the result is a rotation, not a mirror image.
  const int mirror=!sensor->status.hmirror;
  const int flip=!sensor->status.vflip;
  if (sensor->set_hmirror(sensor,mirror)!=0 || sensor->set_vflip(sensor,flip)!=0) {
    Serial.println("OV3660 rotation configuration failed");
    return false;
  }
  // Discard any JPEG buffered before the orientation was changed.
  auto* initial=esp_camera_fb_get();
  if (!initial) return false;
  esp_camera_fb_return(initial);
  Serial.println("OV3660 rotation=180");
  return true;
}

void setup() {
  if (RELAY_PIN>=0) {
    auto pin=static_cast<gpio_num_t>(RELAY_PIN);
    relayFault=gpio_set_level(pin,!RELAY_ACTIVE_HIGH)!=ESP_OK ||
               gpio_set_direction(pin,GPIO_MODE_OUTPUT)!=ESP_OK;
  }
  Serial.begin(115200);
  if (relayFault) return;
  if (!initCamera()) { idleReason="Camera idle: check verified OV3660 DVP map and OPI PSRAM."; return; }
  Serial.println("OV3660 ready");
  if (strlen(DEVICE_KEY)!=64 || !String(BASE_URL).startsWith("https://") || !strlen(TRUST_CA)) {
    idleReason="Configuration invalid: check private provisioning"; return;
  }
  for (int i=0;i<32;++i) {
    char pair[3]={DEVICE_KEY[i*2],DEVICE_KEY[i*2+1],0};
    if (!isxdigit(pair[0]) || !isxdigit(pair[1])) { idleReason="Configuration invalid: device key format"; return; }
    keyBytes[i]=strtoul(pair,nullptr,16);
  }
  esp_timer_create_args_t args={}; args.callback=turnOff; args.name="relay_off";
  if (esp_timer_create(&args,&cutOff)!=ESP_OK) { idleReason="Relay timer initialization failed"; return; }
  Serial.println(Sound::begin() ? "Buzzer enabled" : "Buzzer log only");
  esp_timer_create_args_t notice={}; notice.callback=closingReminder; notice.name="relay_notice";
  if (esp_timer_create(&notice,&closingCue)!=ESP_OK) closingCue=nullptr;
  tls.setCACert(TRUST_CA);
  WiFi.mode(WIFI_STA); WiFi.setAutoReconnect(true); WiFi.begin(WIFI_NAME,WIFI_PASS);
  Serial.println("Wi-Fi connection started");
  ready=true;
}

void loop() {
  if (relayFault) {
    turnOff(nullptr);
    reportWait("Relay GPIO/timer fault: disconnect load and inspect");
    delay(50); return;
  }
  if (!ready) { reportWait(idleReason); delay(500); return; }
  auto wifiStatus=WiFi.status();
  static uint32_t lastReconnect=0;
  if (wifiStatus!=WL_CONNECTED) {
    previousFrame="";
    if (linkState.failure(millis())) Sound::play("offline");
    if (networkReady) tls.stop();
    networkReady=false;
    clockReported=false;
    uint32_t now=millis();
    if (now-lastWaitLog>=5000) {
      Serial.printf("Waiting for Wi-Fi status=%d\n",static_cast<int>(wifiStatus));
      lastWaitLog=now;
    }
    if (now-lastReconnect>=15000) {
      lastReconnect=now;
      WiFi.reconnect();
    }
    delay(linkState.retryMs()); return;
  }
  if (!networkReady) {
    Serial.printf("Wi-Fi connected IP=%s RSSI=%d dBm\n",WiFi.localIP().toString().c_str(),static_cast<int>(WiFi.RSSI()));
    configTime(0,0,NTP_HOST);
    networkReady=true;
    Serial.println("NTP synchronization requested");
  }
  if (utcMs()<1700000000000LL) {
    previousFrame="";
    if (linkState.failure(millis())) Sound::play("offline");
    reportWait("Waiting for NTP time; check DNS and NTP connectivity");
    delay(500); return;
  }
  if (!clockReported) { Serial.println("Clock ready"); clockReported=true; }
  if (bootId.isEmpty()) bootId=randomId();
  reportStopped();
  if (!ready) return;
  uint32_t started=millis();
  // A single framebuffer can hold a JPEG from before a network stall.
  auto* buffered=esp_camera_fb_get();
  if (!buffered) {
    previousFrame="";
    if (linkState.failure(millis())) Sound::play("offline");
    reportWait("Camera not ready"); delay(linkState.retryMs()); return;
  }
  esp_camera_fb_return(buffered);
  auto* frame=esp_camera_fb_get();
  if (!frame) {
    previousFrame="";
    if (linkState.failure(millis())) Sound::play("offline");
    reportWait("Camera JPEG capture failed"); delay(linkState.retryMs()); return;
  }
  Ticket pending=makeTicket();
  String reply;
  bool ok=frame->format==PIXFORMAT_JPEG && post(VERIFY,pending,frame->buf,frame->len,reply);
  esp_camera_fb_return(frame);
  String decision="ERROR", reason="transport_or_invalid_reply";
  int64_t expires=0;
  bool verified=ok && verifyReply(reply,pending,started,decision,reason,expires);
  String cue;
  uint32_t interval=300;
  if (verified) {
    int first=reason.indexOf('|'), last=reason.lastIndexOf('|');
    if (first>0 && last>first) {
      cue=reason.substring(first+1,last);
      long period=reason.substring(last+1).toInt();
      if (period>=150 && period<=1000) interval=period;
      reason=reason.substring(0,first);
    }
  }
  Serial.printf("request=%s decision=%s reason=%s latency_ms=%lu\n",pending.request.c_str(),decision.c_str(),reason.c_str(),(unsigned long)(millis()-started));
  if (!verified || decision=="ERROR" || WiFi.status()!=WL_CONNECTED) {
    previousFrame="";
    if (linkState.failure(millis())) Sound::play("offline");
    reportStopped();
    delay(linkState.retryMs());
    return;
  }
  previousFrame=pending.request;
  bool recovered=linkState.success(millis());
  if (decision=="GRANTED") {
    pulse(pending.request,expires);
  } else if (stopped) {
    // A missed tick is safer than replaying a stale countdown after a stall.
    bool tick=cue.startsWith("tick") || cue=="wait";
    bool current=utcMs()<expires && (!tick || (reason=="cooldown" && RELAY_PIN>=0 && millis()-started<1000));
    if (current && cue.length() && cue!="none") Sound::play(cue.c_str(),false);
    else if (recovered && reason=="no_face") Sound::play("ready");
  }
  reportStopped();
  uint32_t spent=millis()-started;
  delay(spent<interval ? interval-spent : 10);
}
