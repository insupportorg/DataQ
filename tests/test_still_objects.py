"""Objects whose box never moves are hidden. python tests/test_still_objects.py

Runs the production VOD_Data and update_trackers on a fake clock with scene maxStill, and
reads the tracker messages and detections lists they publish.
"""
from native_harness import APP, GLIB_STUBS, LENS_PAYLOAD, function, run

source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
start_marker = "#define LOG_TRACE(fmt, args...) {}"
start = source.index(start_marker) + len(start_marker)
body = source[start:source.index("int ObjectDetection_Init(")]
clock = function(source, "static double get_epoch_ms(")
body = body.replace(clock, "static double fake_now, clock_error;\n"
                    "static double get_epoch_ms() { return fake_now + clock_error; }")
body = body.replace(function(source, "static double get_monotonic_ms("),
                    "static double get_monotonic_ms() { return fake_now; }")

run(r'''
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#include "ObjectDetection.h"
#include "VOD.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)
#define LOG_WARN(...) fprintf(stderr, __VA_ARGS__)
#define LOG_TRACE(...) do {} while (0)
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
''' + GLIB_STUBS + r'''
static const char* ACAP_DEVICE_Prop(const char *name) { (void)name; return NULL; }
''' + LENS_PAYLOAD + body + r'''

static int count, active, listed;   /* tracker messages, the last one's active, last list's size */
static double birth, idle;
static void on_tracker(cJSON *tracker, int timer) {
    (void)timer;
    count++;
    active = cJSON_IsTrue(cJSON_GetObjectItem(tracker, "active"));
    birth = cJSON_GetObjectItem(tracker, "birth")->valuedouble;
    idle = cJSON_GetObjectItem(tracker, "idle")->valuedouble;
    cJSON_Delete(tracker);
}
static void on_detections(cJSON *list, int lens) {
    (void)lens;
    listed = cJSON_GetArraySize(list);
    cJSON_Delete(list);
}

static void observe(double now, const char *label, float confidence, int x, int y, int w, int h, bool updated) {
    vod_object_t object;
    memset(&object, 0, sizeof(object));
    strcpy(object.id, "1");
    strcpy(object.class_name, label);
    object.confidence = confidence;
    object.x = x; object.y = y; object.w = w; object.h = h;
    object.active = true;
    object.updated = updated;
    fake_now = now;
    VOD_Data(1, &object, 1, NULL);
}
static void box(double now, int x, int y, int w, int h) { observe(now, "human", 80, x, y, w, h, true); }
static void timer_at(double now) { fake_now = now; update_trackers(NULL); }
static void configure(const char *json) {
    cJSON *scene = cJSON_Parse(json);
    ObjectDetection_Config(1, scene, NULL);
    cJSON_Delete(scene);
    count = active = listed = 0;
}
/* The same box every 500 ms with the 1 s timer, in (from, to] */
static void hold(double from, double to, int x, int y, int w, int h) {
    for (double now = from + 500; now <= to; now += 500) {
        box(now, x, y, w, h);
        timer_at(now);
    }
}

int main(void) {
    trackerCallback = on_tracker;
    detectionsCallback = on_detections;
    const double t = 1000000;

    /* Off, the default: a still object is published from its first frame and stays */
    configure("{\"confidence\":60}");
    box(t, 400, 400, 50, 200);
    CHECK(count == 1 && active && listed == 1);
    hold(t, t + 600000, 400, 400, 50, 200);
    CHECK(active && listed == 1);

    /* An unused machine is never published, also when its box wobbles by the threshold
     * (2 units by default) or the camera repeats it without a new detection */
    configure("{\"confidence\":60,\"maxStill\":120}");
    box(t, 400, 400, 50, 200);
    for (int i = 1; i <= 2000; i++) {
        double now = t + i * 500;
        if (i % 5 == 0) observe(now, "human", 0, 400, 400, 50, 200, false);
        else box(now, 400 + 2 * (i % 2), 400 - 2 * (i % 2), 50, 200);
        timer_at(now);
        CHECK(listed == 0);
    }
    CHECK(count == 0);
    ObjectDetection_Reset();
    CHECK(count == 0);

    /* A small movement publishes it, with its birth there. Only the top of the box moves,
     * so the bottom-center COG stays put and idle keeps counting. */
    configure("{\"confidence\":60,\"cog\":1,\"maxStill\":120}");
    box(t, 400, 400, 50, 200);
    CHECK(count == 0 && listed == 0);
    box(t + 100, 400, 403, 50, 197);
    CHECK(count == 1 && active && listed == 1 && birth == t + 100);
    double now = t + 100;
    for (int i = 0; i < 20; i++) {   /* a repetition every 60 s for 20 minutes */
        hold(now, now + 60000, 400, 403 + 3 * (i % 2), 50, 197 - 3 * (i % 2));
        now += 60000;
        CHECK(active && listed == 1 && birth == t + 100);
    }
    timer_at(now + 2000);
    CHECK(idle > 1000);

    /* It is hidden, once, when the box has been still for maxStill, and ends its segment */
    configure("{\"confidence\":60,\"maxStill\":120}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 410, 400, 50, 200);
    hold(t + 100, t + 120100, 410, 400, 50, 200);
    CHECK(active && listed == 1);
    box(t + 120200, 410, 400, 50, 200);
    CHECK(!active);
    int ended = count;
    hold(t + 120200, t + 200200, 410, 400, 50, 200);
    CHECK(count == ended && listed == 0);
    /* and a small movement, far below the 50 units that end idle, brings it back */
    box(t + 200300, 410, 397, 50, 203);
    CHECK(count == ended + 1 && active && listed == 1 && birth == t + 200300);

    /* Slow drift adds up: the box is compared with the one at its last movement */
    configure("{\"confidence\":60,\"maxStill\":120,\"stillThreshold\":10}");
    for (int i = 0; i <= 10; i++) box(t + i * 1000, 400 + i, 400, 50, 200);
    CHECK(count == 0);
    box(t + 11000, 411, 400, 50, 200);
    CHECK(count == 1 && active);

    /* A significant movement counts whatever the threshold: here both axes move 40 */
    configure("{\"confidence\":60,\"maxStill\":120,\"stillThreshold\":45}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 440, 440, 50, 200);
    CHECK(count == 1 && active);

    /* maxIdle keeps its own rule: once it hides an object, only 50 units wake it */
    configure("{\"confidence\":60,\"maxStill\":120,\"maxIdle\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 410, 400, 50, 200);
    CHECK(count == 1 && active);
    for (int i = 1; i <= 13; i++) box(t + 100 + i * 1000, 410 + 5 * (i % 2), 400, 50, 200);
    CHECK(!active && listed == 0);
    ended = count;
    box(t + 14000, 420, 400, 50, 200);
    CHECK(count == ended);
    box(t + 14100, 470, 400, 50, 200);
    CHECK(count == ended + 1 && active);

    /* Something that turned still before it passed the confidence filter, or while its class
     * was ignored, comes back without a stray birth or exit */
    configure("{\"confidence\":60,\"maxStill\":10,\"ignoreClass\":[\"Bag\"]}");
    observe(t, "human", 40, 400, 400, 50, 200, true);
    observe(t + 100, "human", 40, 410, 400, 50, 200, true);
    observe(t + 11000, "human", 40, 410, 400, 50, 200, true);
    observe(t + 11100, "human", 80, 410, 400, 50, 200, true);
    CHECK(count == 0 && listed == 0);
    observe(t + 11200, "human", 80, 415, 400, 50, 200, true);
    CHECK(count == 1 && active);
    observe(t + 11300, "bag", 80, 415, 400, 50, 200, true);
    CHECK(count == 2 && !active);
    observe(t + 30000, "bag", 80, 415, 400, 50, 200, true);
    observe(t + 30100, "human", 80, 415, 400, 50, 200, true);
    CHECK(count == 2 && listed == 0);
    observe(t + 30200, "human", 80, 420, 400, 50, 200, true);
    CHECK(count == 3 && active && birth == t + 30200);

    /* A detection that the filter rejects cannot show a hidden object by a small shift, nor
     * can the return to its normal box. A significant movement still can. */
    configure("{\"confidence\":60,\"maxStill\":120}");
    box(t, 400, 400, 50, 200);
    observe(t + 100, "human", 15, 400, 390, 50, 210, true);
    box(t + 200, 400, 400, 50, 200);
    CHECK(count == 0 && listed == 0);
    observe(t + 300, "human", 15, 460, 400, 50, 200, true);
    CHECK(count == 1 && active && listed == 1);

    /* A visible one is kept by its movements also while its score is low */
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 405, 400, 50, 200);
    for (int i = 1; i <= 60; i++) observe(t + 100 + i * 1000, "human", 40, 405 + 5 * (i % 2), 400, 50, 200, true);
    CHECK(active && listed == 1 && birth == t + 100);

    /* Idle counts on when a small movement shows an object again, */
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 405, 400, 50, 200);
    hold(t + 100, t + 30100, 405, 400, 50, 200);
    CHECK(!active && listed == 0);
    box(t + 31000, 410, 400, 50, 200);
    CHECK(active && birth == t + 31000 && idle == 31);
    /* and starts over with a significant one */
    hold(t + 31000, t + 50000, 410, 400, 50, 200);
    CHECK(!active && listed == 0);
    box(t + 51000, 470, 400, 50, 200);
    CHECK(active && birth == t + 51000 && idle == 0);

    /* So maxIdle hides an object that jitters now and then as it does without maxStill */
    configure("{\"confidence\":60,\"maxStill\":10,\"maxIdle\":60}");
    box(t, 400, 400, 50, 200);
    for (int i = 1; i <= 30; i++) {   /* a shift every 20 s for 10 minutes */
        box(t + i * 20000 - 5000, 400 + 5 * ((i - 1) % 2), 400, 50, 200);
        box(t + i * 20000, 400 + 5 * (i % 2), 400, 50, 200);
        if (i == 2) CHECK(active && listed == 1);
        if (i == 4) ended = count;
        if (i >= 4) CHECK(!active && listed == 0 && count == ended);
    }
    box(t + 601000, 470, 400, 50, 200);
    CHECK(count == ended + 1 && active && listed == 1);

    /* A clock correction neither hides an object nor keeps it */
    configure("{\"confidence\":60,\"maxStill\":120}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 410, 400, 50, 200);
    clock_error = 600000;
    box(t + 1000, 410, 400, 50, 200);
    CHECK(count == 1 && active && listed == 1);
    clock_error = -3600000;
    hold(t + 1000, t + 121000, 410, 400, 50, 200);
    CHECK(!active && listed == 0);
    clock_error = 0;

    puts("PASS: still objects stay hidden, and small box movements show and keep the others.");
    return 0;
}
''', sources=("cJSON.c",))
