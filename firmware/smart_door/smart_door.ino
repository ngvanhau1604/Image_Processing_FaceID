#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <esp_camera.h>
#include <esp_wifi.h>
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
#include "transport.h"
Transport::CameraRate cameraRate;
Sound::Link linkState;
esp_timer_handle_t closingCue = nullptr;
uint32_t nextStopRetry = 0;
bool stopReported = false;

struct Ticket { String request, nonce, binding; int64_t sent; };
const char* VERIFY = "/api/v1/access/verify";
const char* ACK = "/api/v1/access/ack";
constexpr int PULSE_MS = 4000;
constexpr uint32_t WINDOW_MS = 6500;
constexpr uint32_t REMIND_MS = PULSE_MS - 700;
static_assert(PULSE_MS>700, "Invalid reminder timing");
static_assert(PULSE_MS > 0 && PULSE_MS < 5000, "Unsupported demo pulse");
// No automatic looping on the physical output. Additional local bench interlock.
constexpr uint32_t MIN_OFF_MS = 6000;
constexpr uint32_t TIMER_GUARD_US = 10000;
// Keep HTTPClient's framing and CA verification. Bound each TLS write, including
// on cores that submit the entire JPEG in one call.
class DoorTLS : public WiFiClientSecure {
 public:
  using WiFiClientSecure::connect;
  uint32_t worstWrite=0, written=0;
  uint32_t connectMs=0, sendMs=0, lastWrite=0, connections=0;
  int connect(const char* host, uint16_t port, int32_t timeout) override {
    uint32_t start=millis();
    ++connections;
    int rc=WiFiClientSecure::connect(host,port,timeout);
    connectMs+=millis()-start;
    return rc;
  }
  size_t write(const uint8_t* bytes,size_t length) override {
    uint32_t start=millis();
    size_t done=0;
    while (done<length) {
      size_t chunk=length-done;
      if (chunk>4096) chunk=4096;
      uint32_t at=millis();
      size_t n=WiFiClientSecure::write(bytes+done,chunk);
      uint32_t duration=millis()-at;
      if (duration>worstWrite) worstWrite=duration;
      written+=n;
      if (!n) break;
      done+=n;
    }
    lastWrite=millis();
    sendMs+=lastWrite-start;
    return done;
  }
};
DoorTLS tls;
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

Ticket makeTicket(uint32_t ageMs) {
  Ticket t;
  t.request = randomId(); t.nonce = randomId(); t.sent = utcMs()-ageMs;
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
    http.addHeader("X-Door-Feedback","2");
    http.addHeader("X-Door-Previous",previousFrame.isEmpty() ? String("reset") : previousFrame);
    if (RELAY_PIN<0) http.addHeader("X-Door-Output","disabled");
  }
  http.addHeader("X-Device",DEVICE_ID); http.addHeader("X-Boot",bootId);
  http.addHeader("X-Request",t.request); http.addHeader("X-Nonce",t.nonce);
  http.addHeader("X-Sent",String(t.sent)); http.addHeader("X-Signature",signature);
  uint32_t begin=millis(), before=tls.connections;
  tls.worstWrite=tls.written=tls.connectMs=tls.sendMs=0;
  tls.lastWrite=begin;
  int status=http.POST(data,len);
  bool ok=status==200 && http.getSize()>0 && http.getSize()<512;
  if (!ok) Serial.printf("HTTPS path=%s status=%d response_bytes=%d\n",path,status,http.getSize());
  if (ok) {
    reply=http.getString();
    ok=reply.length()==size_t(http.getSize());
  }
  static unsigned errors=0;
  if (!ok) ++errors;
  Serial.printf("request=%s path=%s bytes=%u status=%d connect_ms=%lu tx_ms=%lu reply_ms=%lu reused=%d connections=%lu errors=%u worst_write_ms=%lu tls_written=%lu\n",
    t.request.c_str(),path,(unsigned)len,status,(unsigned long)tls.connectMs,(unsigned long)tls.sendMs,
    (unsigned long)(tls.lastWrite==begin && !tls.sendMs && tls.connectMs ? 0 : millis()-tls.lastWrite),
    before==tls.connections,(unsigned long)tls.connections,errors,
    (unsigned long)tls.worstWrite,(unsigned long)tls.written);
  http.end();
  if (!ok) tls.stop();
  static uint32_t resync=0;
  if (status==401 && (!resync || millis()-resync>15000)) {
    resync=millis();
    Serial.println("HTTP 401: requesting clock sync; check device registration if repeated");
    configTime(0,0,NTP_HOST);
  }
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
    if (post(ACK,makeTicket(0),reinterpret_cast<uint8_t*>(body.begin()),body.length(),reply)) return true;
  }
  return false;
}

void closingReminder(void*) {
  // The shared ESP timer task must never wait for Serial, audio or the network.
  if (!stopped && Sound::queue && millis()-pulseBegan<PULSE_MS-400) {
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
  if (closingCue && Sound::queue && esp_timer_start_once(closingCue,REMIND_MS*1000ULL)!=ESP_OK)
    Serial.println("closing timer failed");
  // Do not send an informational "started" ACK synchronously here: two HTTP
  // attempts could block capture and stopped reporting for seconds. The
  // backend treats pending -> stopped as authoritative and accepts stopped
  // directly; reportStopped() retries until that confirmation lands.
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
  c.pixel_format=PIXFORMAT_JPEG; c.frame_size=FRAMESIZE_VGA; c.jpeg_quality=cameraRate.quality;
  c.fb_count=2; c.fb_location=CAMERA_FB_IN_PSRAM; c.grab_mode=CAMERA_GRAB_LATEST;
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
#if ARDUINO_USB_CDC_ON_BOOT && ARDUINO_USB_MODE
  // A paused Serial monitor must not stall capture or relay acknowledgements.
  Serial.setTxBufferSize(2048);
  Serial.setTxTimeoutMs(5);
#endif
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
  tls.setHandshakeTimeout(4);
  WiFi.mode(WIFI_STA); WiFi.setSleep(false); WiFi.setAutoReconnect(true); WiFi.begin(WIFI_NAME,WIFI_PASS);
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
    Sound::schedule();
    previousFrame="";
    if (linkState.failure(millis())) Serial.println("link=offline (no beep; web notifies)");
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
    WiFi.setSleep(false);
    wifi_ps_type_t ps=WIFI_PS_NONE;
    int psState=esp_wifi_get_ps(&ps)==ESP_OK ? int(ps) : -1;
    Serial.printf("Wi-Fi ps=%d channel=%d (0=no power save)\n",ps,int(WiFi.channel()));
    Serial.printf("Wi-Fi connected IP=%s RSSI=%d dBm\n",WiFi.localIP().toString().c_str(),static_cast<int>(WiFi.RSSI()));
    configTime(0,0,NTP_HOST);
    networkReady=true;
    Serial.println("NTP synchronization requested");
  }
  if (utcMs()<1700000000000LL) {
    Sound::schedule();
    previousFrame="";
    if (linkState.failure(millis())) Serial.println("link=offline (no beep; web notifies)");
    reportWait("Waiting for NTP time; check DNS and NTP connectivity");
    delay(500); return;
  }
  if (!clockReported) { Serial.println("Clock ready"); clockReported=true; }
  if (bootId.isEmpty()) bootId=randomId();
  reportStopped();
  if (!ready) return;
  uint32_t started=millis();
  static uint32_t lastCapture=0, previousDone=0, planned=0;
  uint32_t idleMs=previousDone ? started-previousDone : 0;
  camera_fb_t* frame=nullptr;
  int64_t ageUs=0;
  for (int attempt=0;attempt<3;++attempt) {
    frame=esp_camera_fb_get();
    if (!frame) break;
    ageUs=esp_timer_get_time()-(int64_t(frame->timestamp.tv_sec)*1000000+frame->timestamp.tv_usec);
    if (ageUs>=0 && ageUs<=200000) break;
    esp_camera_fb_return(frame);
    frame=nullptr;
  }
  if (!frame) {
    Sound::schedule();
    previousFrame="";
    if (linkState.failure(millis())) Serial.println("link=offline (no beep; web notifies)");
    reportWait("Camera JPEG capture failed"); delay(linkState.retryMs()); return;
  }
  Ticket pending=makeTicket((ageUs+999)/1000);
  Serial.printf("request=%s capture_ms=%lu frame_age_ms=%ld gap_ms=%lu RSSI=%d jpeg_q=%d idle_ms=%lu planned_ms=%lu\n",pending.request.c_str(),
    (unsigned long)(millis()-started),(long)(ageUs/1000),(unsigned long)(lastCapture ? started-lastCapture : 0),(int)WiFi.RSSI(),cameraRate.quality,(unsigned long)idleMs,(unsigned long)planned);
  lastCapture=started;
  String reply;
  unsigned jpegBytes=frame->len;
  uint32_t uploadStart=millis();
  bool ok=frame->format==PIXFORMAT_JPEG && post(VERIFY,pending,frame->buf,frame->len,reply);
  previousDone=millis();
  esp_camera_fb_return(frame);
  String decision="ERROR", reason="transport_or_invalid_reply";
  int64_t expires=0;
  bool verified=ok && verifyReply(reply,pending,started,decision,reason,expires);
  String cue;
  int64_t waitEnd=0;
  uint32_t interval=300;
  if (verified) {
    int first=reason.indexOf('|'), second=reason.indexOf('|',first+1);
    if (first>0 && second>first) {
      int third=reason.indexOf('|',second+1);
      cue=reason.substring(first+1,second);
      long period=reason.substring(second+1).toInt();
      if (third>second && reason.length()==size_t(third+14))
        waitEnd=strtoll(reason.c_str()+third+1,nullptr,10);
      if (period>=150 && period<=1000) interval=period;
      reason=reason.substring(0,first);
    }
  }
  Serial.printf("request=%s decision=%s reason=%s latency_ms=%lu\n",pending.request.c_str(),decision.c_str(),reason.c_str(),(unsigned long)(millis()-started));
  static bool idle=false;
  if (verified && decision!="ERROR") idle=reason=="no_face";
  int nextQ=cameraRate.target(jpegBytes,previousDone-uploadStart,!verified || decision=="ERROR",idle);
  if (nextQ!=cameraRate.quality) {
    auto* sensor=esp_camera_sensor_get();
    if (sensor && sensor->set_quality && sensor->set_quality(sensor,nextQ)==0) cameraRate.applied(nextQ);
    else Serial.println("Camera quality update failed");
  }
  if (!verified || decision=="ERROR" || WiFi.status()!=WL_CONNECTED) {
    Sound::schedule();
    previousFrame="";
    if (linkState.failure(millis())) Serial.println("link=offline (no beep; web notifies)");
    reportStopped();
    planned=Transport::retryDelay(linkState.failures,millis()-started);
    delay(planned);
    return;
  }
  previousFrame=pending.request;
  linkState.success(millis());
  int64_t now=utcMs();
  bool waiting=decision=="DENIED" && reason=="cooldown" && RELAY_PIN>=0 && stopped &&
               waitEnd>now && waitEnd-now<=MIN_OFF_MS && now<expires && now>=pending.sent &&
               now-pending.sent<2200;
  int64_t lease=pending.sent+2200;
  if (waiting) Sound::schedule(waitEnd-now,(expires<lease ? expires : lease)-now,cue=="wait");
  else Sound::schedule();
  if (decision=="GRANTED") {
    pulse(pending.request,expires);
  } else if (stopped) {
    bool current=utcMs()<expires && !cue.startsWith("tick") && (cue!="wait" || (waiting && waitEnd-now>250));
    if (current && cue.length() && cue!="none") Sound::play(cue.c_str(),false);
  }
  reportStopped();
  uint32_t spent=millis()-started;
  planned=spent<interval ? interval-spent : 10;
  delay(planned);
}
