"""Regression: python tests/test_vod_init.py (see native_harness.py for compiler setup).

Exercise startup and recovery with a deterministic worker scheduler and SDK stubs.
The main thread and healthy lenses must keep running while a subscription blocks.
"""
import re
from native_harness import APP, function, run

vod = (APP / "VOD.c").read_text(encoding="utf-8-sig")
types = vod[vod.index("typedef struct {"):vod.index("static vod_internal_ctx_t g_ctx")]
limits = "\n".join(re.search(rf"^static [^;\n]*\b{name}\b[^;\n]*;", vod, re.M).group(0) for name in (
    "DETECTION_TIMEOUT_SECONDS", "MAX_CONSECUTIVE_TIMEOUTS",
))
functions = "\n".join(function(vod, signature) for signature in (
    "static int vod_channel_of_lens(",
    "static bool vod_wait_for_stop(",
    "static gboolean vod_report_subscriptions(",
    "static void vod_recover_subscription(",
    "static void vod_check_subscriptions(",
    "static int vod_subscribe_lens(",
    "static gpointer vod_run_subscriptions(",
    "void VOD_Shutdown(",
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
#define GMutex test_mutex_t
#define g_mutex_lock test_lock
#define g_mutex_unlock test_unlock
static GMutex vod_mutex;
static GMutex detection_mutex;

static int vod_predictions;
typedef int64_t gint64;
#define G_USEC_PER_SEC 1000000
#define G_SOURCE_REMOVE 0
static gint64 clock_us = 100000000;
static gint64 g_get_monotonic_time(void) { return clock_us; }
static guint g_timeout_add_seconds(guint seconds, GSourceFunc function, gpointer data) { return 1; }

typedef int GThread;
static GThread worker, *subscription_thread;
static gpointer (*scheduled_worker)(gpointer);
static int on_worker, reports, notifications, fail_worker;
static bool vod_stopping;
static int subscription_wakeup;
static void (*subscriptions_changed)(void);
static GThread *g_thread_try_new(const char *name, gpointer (*fn)(gpointer), gpointer data, void *error) {
    CHECK(!on_worker && !vod_mutex.held);
    if (fail_worker) return NULL;
    scheduled_worker = fn;
    return &worker;
}
static void g_thread_join(GThread *thread) { CHECK(!on_worker && !vod_mutex.held && thread == &worker); }
static void g_cond_signal(int *cond) { CHECK(vod_mutex.held); }
static int g_cond_wait_until(int *cond, test_mutex_t *mutex, gint64 until) {
    CHECK(on_worker && mutex->held);
    /* End the startup simulation at its first watchdog sleep. The test drives
     * watchdog checks separately, including the half-second recovery delay. */
    if (until >= clock_us + 5 * G_USEC_PER_SEC) vod_stopping = true;
    return 0;
}
static GSourceFunc posted_report;
static void g_main_context_invoke(void *ctx, GSourceFunc fn, gpointer arg) {
    CHECK(on_worker && !vod_mutex.held);
    posted_report = fn;
    ++notifications;
}
static void changed(void) { CHECK(!on_worker); ++reports; }
''' + limits + "\n" + types + r'''
static vod_internal_ctx_t g_ctx = {0};
static vod_channel_t g_ch[VOD_MAX_LENSES];
static int g_lens_count = 0;

/* What a scene does with the locks: VOD.c's detection_callback, then VOD_Data */
static int vod_scenes, od_scenes;
static void detection_callback(const uint8_t *data, size_t size, void *user_data) {
    vod_channel_t *ch = (vod_channel_t*)user_data;
    g_mutex_lock(&vod_mutex);
    CHECK(ch == &g_ch[0] && ch->lens == 1);
    vod_scenes++;
    g_mutex_unlock(&vod_mutex);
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
    CHECK(on_worker && !vod_mutex.held && !detection_mutex.held);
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

static int unsubscribes;
int video_object_detection_subscriber_unsubscribe(video_object_detection_subscriber_t *subscriber) {
    CHECK(!vod_mutex.held);
    unsubscribes++;
    return 0;
}
static void clear_object_map(vod_channel_t *ch) {}
static void video_object_detection_subscriber_det_classes_free(video_object_detection_subscriber_class_t **c, int n) {}
void vod__detector_information__free_unpacked(VOD__DetectorInformation *value, ProtobufCAllocator *allocator) {}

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

static void finish_startup(void) {
    CHECK(scheduled_worker != NULL);
    on_worker = 1;
    scheduled_worker(NULL);
    scheduled_worker = NULL;
    on_worker = 0;
    vod_stopping = false;
    while (notifications > 0) {
        --notifications;
        posted_report(NULL);
    }
}

int main(void) {
    int lenses[VOD_MAX_LENSES];
    failing_channel = 2;
    CHECK(ObjectDetection_Init(on_detections, on_tracker, 4, changed) == 1);
    CHECK(subscribes == 0 && VOD_Lenses(lenses, VOD_MAX_LENSES) == 0);
    CHECK(detectionsCallback == on_detections && trackerCallback == on_tracker);
    finish_startup();
    CHECK(subscribes == 4 && vod_scenes == 3 && od_scenes == 3 && reports == 4);
    CHECK(VOD_Lenses(lenses, VOD_MAX_LENSES) == 3 && lenses[0] == 1 && lenses[1] == 2 && lenses[2] == 4);
    CHECK(g_lens_count == 4);

    /* A failed recovery removes only that lens from the active set. A later
     * retry subscribes the same handle without unsubscribing it twice. */
    on_worker = 1;
    clock_us += 400 * (gint64)G_USEC_PER_SEC;
    g_ch[0].last_detection_time = g_ch[3].last_detection_time = clock_us / G_USEC_PER_SEC;
    failing_channel = 1;
    vod_check_subscriptions();
    CHECK(unsubscribes == 0);
    vod_check_subscriptions();
    CHECK(unsubscribes == 1 && subscribes == 5 && od_scenes == 4);
    CHECK(VOD_Lenses(lenses, VOD_MAX_LENSES) == 2 && lenses[1] == 4);
    failing_channel = -1;
    vod_check_subscriptions();
    CHECK(unsubscribes == 1 && subscribes == 6 && od_scenes == 5);
    CHECK(VOD_Lenses(lenses, VOD_MAX_LENSES) == 3 && lenses[1] == 2);
    on_worker = 0;
    VOD_Shutdown();
    CHECK(unsubscribes == 4 && VOD_Lenses(lenses, VOD_MAX_LENSES) == 0);

    /* A primary lens failure skips further subscriptions and reports zero. */
    failing_channel = 0;
    CHECK(VOD_Init(VOD_Data, NULL, 0, 4, changed) == 0);
    finish_startup();
    CHECK(subscribes == 7 && VOD_Lenses(lenses, VOD_MAX_LENSES) == 0);
    VOD_Shutdown();

    fail_worker = 1;
    CHECK(ObjectDetection_Init(on_detections, on_tracker, 1, changed) == 0);
    VOD_Shutdown();
    puts("PASS: asynchronous lens startup, failures, recovery retries and shutdown.");
    return 0;
}
''', sources=("cJSON.c",))
