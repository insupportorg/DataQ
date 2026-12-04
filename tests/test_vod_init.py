"""Regression: python tests/test_vod_init.py (see native_harness.py for compiler setup).

ObjectDetection_Init -> VOD_Init subscribes lens 1, then lenses 2..N, which can
take minutes each. Lens 1's scenes arrive meanwhile and take vod_mutex (VOD.c)
and detection_mutex (VOD_Data in ObjectDetection.c), so neither may be held
across a subscribe. VOD_Init also runs on exactly the lenses it is given.
"""
import re
from native_harness import APP, function, run

vod = (APP / "VOD.c").read_text(encoding="utf-8-sig")
types = vod[vod.index("typedef struct {"):vod.index("static vod_internal_ctx_t g_ctx")]
limits = "\n".join(re.search(rf"^static [^;\n]*\b{name}\b[^;\n]*;", vod, re.M).group(0) for name in (
    "watchdog_timer_id", "DETECTION_TIMEOUT_SECONDS", "MAX_CONSECUTIVE_TIMEOUTS",
))
functions = "\n".join(function(vod, signature) for signature in (
    "static int vod_channel_of_lens(",
    "static int vod_subscribe_lens(",
    "int VOD_Init(",
    "int VOD_Lenses(",
))
od = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
od_init = function(od, "int ObjectDetection_Init(")

run(r'''
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "VOD.h"
#include "ObjectDetection.h"
#include "video_object_detection.pb-c.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)
#define LOG(...) ((void)0)
#define LOG_WARN(...) ((void)0)
#define LOG_TRACE(...) ((void)0)
typedef unsigned int guint;
typedef int gboolean;
typedef void* gpointer;
typedef gboolean (*GSourceFunc)(gpointer);
#define VIDEO_OBJECT_DETECTION_SUBSCRIBER_SUCCESS 0
typedef struct sdk_class video_object_detection_subscriber_class_t;
typedef struct sdk_subscriber { int channel; } video_object_detection_subscriber_t;
typedef void (*video_object_detection_subscriber_get_detection_callback_t)(const uint8_t*, size_t, void*);

/* Mutexes that a scene from another thread would block on while they are held */
typedef struct { int held; } test_mutex_t;
static void test_lock(test_mutex_t *m) { CHECK(!m->held); m->held = 1; }
static void test_unlock(test_mutex_t *m) { CHECK(m->held); m->held = 0; }
#define pthread_mutex_t test_mutex_t
#define pthread_mutex_lock test_lock
#define pthread_mutex_unlock test_unlock
#define GMutex test_mutex_t
#define g_mutex_lock test_lock
#define g_mutex_unlock test_unlock
static pthread_mutex_t vod_mutex;
static GMutex detection_mutex;

static int vod_predictions;
static double g_get_real_time(void) { return 1e8; }
static guint g_timeout_add_seconds(guint seconds, GSourceFunc function, gpointer data) { return 1; }
static gboolean vod_watchdog_timer(gpointer data) { return 0; }
''' + limits + "\n" + types + r'''
static vod_internal_ctx_t g_ctx = {0};
static vod_channel_t g_ch[VOD_MAX_LENSES];
static int g_lens_count = 0;

/* What a scene does with the locks: VOD.c's detection_callback, then VOD_Data */
static int vod_scenes, od_scenes;
static void detection_callback(const uint8_t *data, size_t size, void *user_data) {
    vod_channel_t *ch = (vod_channel_t*)user_data;
    pthread_mutex_lock(&vod_mutex);
    CHECK(ch == &g_ch[0] && ch->lens == 1);
    vod_scenes++;
    pthread_mutex_unlock(&vod_mutex);
    g_ctx.cb(1, NULL, 0, g_ctx.user_data);
}
static void VOD_Data(int lens, const vod_object_t *objects, size_t count, void *user_data) {
    g_mutex_lock(&detection_mutex);
    od_scenes++;
    g_mutex_unlock(&detection_mutex);
}

/* SDK: once lens 1 is subscribed, one of its scenes arrives during each later subscribe */
static video_object_detection_subscriber_get_detection_callback_t scene_callback;
static int subscribes, failing_channel = -1;
int video_object_detection_subscriber_get_version(int *major, int *minor) { *major = 1; *minor = 0; return 0; }
int video_object_detection_subscriber_det_classes_get(video_object_detection_subscriber_class_t **classes[]) {
    *classes = NULL;
    return 1;
}
int video_object_detection_subscriber_get_detector_information(uint8_t **buffer, size_t *size) {
    *buffer = malloc(1);
    *size = 0;
    return 0;
}
static VOD__DetectorInformation info;
VOD__DetectorInformation *vod__detector_information__unpack(ProtobufCAllocator *allocator, size_t len, const uint8_t *data) {
    return &info;
}
int video_object_detection_subscriber_create(video_object_detection_subscriber_t **subscriber, void *user_data, int channel) {
    CHECK(user_data == &g_ch[channel]);
    *subscriber = calloc(1, sizeof(**subscriber));
    (*subscriber)->channel = channel;
    return 0;
}
int video_object_detection_subscriber_set_get_detection_callback(video_object_detection_subscriber_t *subscriber,
        video_object_detection_subscriber_get_detection_callback_t callback) {
    scene_callback = callback;
    return 0;
}
int video_object_detection_subscriber_set_receive_empty_hits(video_object_detection_subscriber_t *subscriber, bool on) {
    return 0;
}
int video_object_detection_subscriber_subscribe(video_object_detection_subscriber_t *const subscriber) {
    subscribes++;
    if (subscriber->channel > 0)
        scene_callback(NULL, 0, &g_ch[0]);
    return subscriber->channel == failing_channel ? -1 : 0;
}
int video_object_detection_subscriber_delete(video_object_detection_subscriber_t **subscriber) {
    free(*subscriber);
    *subscriber = NULL;
    return 0;
}

/* ObjectDetection_Init's other collaborators */
cJSON* Lens_Get(int lens, const char *key) { return cJSON_CreateObject(); }
cJSON* VOD_Label_List(void) { return NULL; }
static const char* NiceName(const char *name) { return name; }
static void ACAP_STATUS_SetObject(const char *group, const char *name, cJSON *data) {}
static gboolean update_trackers(gpointer data) { return 1; }
static void on_detections(cJSON *detections, int lens) { cJSON_Delete(detections); }
static void on_tracker(cJSON *tracker, int timer) { cJSON_Delete(tracker); }
static ObjectDetection_Callback detectionsCallback = 0;
static TrackerDetection_Callback trackerCallback = 0;
''' + functions + "\n" + od_init + r'''

static void unsubscribe_all(void) {
    for (int i = 0; i < VOD_MAX_LENSES; ++i)
        if (g_ch[i].subscriber) video_object_detection_subscriber_delete(&g_ch[i].subscriber);
    subscribes = vod_scenes = od_scenes = 0;
}

int main(void) {
    int lenses[VOD_MAX_LENSES];

    /* Four lenses: lens 1's scenes get through both mutexes while lenses 2..4 subscribe */
    CHECK(ObjectDetection_Init(on_detections, on_tracker, 4) == 1);
    CHECK(subscribes == 4 && vod_scenes == 3 && od_scenes == 3);
    CHECK(!vod_mutex.held && !detection_mutex.held);
    CHECK(detectionsCallback == on_detections && trackerCallback == on_tracker);
    CHECK(VOD_Lenses(lenses, VOD_MAX_LENSES) == 4 && lenses[0] == 1 && lenses[3] == 4 && g_lens_count == 4);

    /* Exactly the lenses asked for: a failing lens is skipped and the others keep lens ids */
    unsubscribe_all();
    failing_channel = 2;
    CHECK(VOD_Init(VOD_Data, NULL, 0, 4) == 0);
    CHECK(VOD_Lenses(lenses, VOD_MAX_LENSES) == 3 && lenses[2] == 4 && g_lens_count == 4 && g_ch[2].lens == 0);
    CHECK(!vod_mutex.held);

    /* One lens: no more subscribes than that */
    unsubscribe_all();
    failing_channel = -1;
    CHECK(VOD_Init(VOD_Data, NULL, 0, 1) == 0);
    CHECK(subscribes == 1 && VOD_Lenses(lenses, VOD_MAX_LENSES) == 1 && g_lens_count == 1);

    /* Lens 1 failing fails detection, with the mutexes released */
    unsubscribe_all();
    failing_channel = 0;
    CHECK(ObjectDetection_Init(on_detections, on_tracker, 4) == 0);
    CHECK(subscribes == 1 && VOD_Lenses(lenses, VOD_MAX_LENSES) == 0);
    CHECK(!vod_mutex.held && !detection_mutex.held);

    puts("PASS: lenses subscribe without vod_mutex or detection_mutex held, on exactly the lenses given.");
    return 0;
}
''', sources=("cJSON.c",))
