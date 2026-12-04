"""Verify retained lens counts and image publication as subscriptions change."""
from native_harness import APP, function, run

main = (APP / "main.c").read_text(encoding="utf-8-sig")
state = main[main.index("enum { MQTT_OFFLINE"):main.index(";", main.index("static unsigned connectionImageLenses")) + 1]
functions = "\n".join(function(main, name) for name in (
    "static void Capture_And_Publish_Image(", "static void Publish_Connected(",
    "static gboolean Capture_Connection_Images(", "static gboolean MQTT_Connected_On_Main(",
    "static void Detection_Subscriptions_Changed(", "void Main_MQTT_Status(",
))

run(r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "Lens.h"
#include "MQTT.h"
#define LOG(...)
#define TRUE 1
#define G_SOURCE_REMOVE 0
#define MAX(a,b) ((a) > (b) ? (a) : (b))
typedef int gboolean, gint;
typedef void* gpointer;
static int publishImage = 1, online, devices, connected, retained_count = -1, announcements;
static int captures[LENS_MAX + 1];
static gboolean (*queued)(gpointer), (*idle)(gpointer);
static void g_main_context_invoke(void *ctx, gboolean (*fn)(gpointer), void *data) { assert(!queued); queued = fn; }
static void g_idle_add(gboolean (*fn)(gpointer), void *data) { idle = fn; }
#define g_atomic_int_get(p) (*(p))
#define g_atomic_int_set(p,v) (*(p) = (v))
static int g_atomic_int_compare_and_exchange(int *p, int old, int next) {
    if (*p != old) return 0;
    *p = next;
    return 1;
}
static const char* ACAP_DEVICE_Prop(const char *key) { return "SERIAL"; }
static void ACAP_STATUS_SetBool(const char *group, const char *key, int value) { connected = value; }
static void ACAP_STATUS_SetString(const char *group, const char *key, const char *value) {}
static cJSON* ObjectDetection_Labels(void) { return cJSON_CreateArray(); }
int MQTT_Publish_JSON(const char *topic, cJSON *message, int qos, int retained) {
    assert(strcmp(topic, "connect/SERIAL") == 0 && retained);
    cJSON* count = cJSON_GetObjectItem(message, "lenses");
    retained_count = count ? count->valueint : -1;
    ++announcements;
    return 1;
}
int Lens_Count(void) { return devices; }
int Lens_Number(int index) { return index + 1; }
void Lens_Set_Active(const int *lenses, int count) { devices = count; }
static int VOD_Lenses(int *lenses, int max) {
    for (int i = 0; i < online; ++i) lenses[i] = i + 1;
    return online;
}
static void MQTT_Publish_Device_Status(void *data) {}
static void Schedule_Noon_Image(void) {}
static void Capture_And_Publish_Lens_Image(int lens) { ++captures[lens]; }
''' + state + "\n" + functions + r'''

static void announce(void) { assert(queued); queued(NULL); queued = NULL; }
static void capture(void) { assert(idle); idle(NULL); idle = NULL; }
int main(void) {
    Main_MQTT_Status(MQTT_CONNECTED);
    Main_MQTT_Status(MQTT_RECONNECTED);  /* Paho can report both at initial connection */
    Detection_Subscriptions_Changed();
    assert(!announcements && !connected);
    announce();
    assert(announcements == 1 && retained_count == 0);
    capture();
    assert(captures[1] == 1);
    online = 2;
    Detection_Subscriptions_Changed();
    assert(connected && retained_count == 2 && announcements == 2);
    capture();
    assert(captures[1] == 1 && captures[2] == 1);
    online = 1;
    Detection_Subscriptions_Changed();
    assert(retained_count == 1);
    online = 2;
    Detection_Subscriptions_Changed();
    assert(retained_count == 2 && !idle);
    Main_MQTT_Status(MQTT_RECONNECTING);
    Main_MQTT_Status(MQTT_RECONNECTED);
    online = 1;
    Detection_Subscriptions_Changed();  /* connection announcement is still queued */
    assert(retained_count == 2 && !idle);
    announce();
    capture();
    assert(retained_count == 1 && captures[1] == 2 && captures[2] == 1);
    puts("PASS: active lens counts and snapshots through startup, recovery and broker reconnect.");
    return 0;
}
''', sources=("cJSON.c",))
