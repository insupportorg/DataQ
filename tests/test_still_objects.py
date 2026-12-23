"""Objects whose box never moves are hidden. python tests/test_still_objects.py

Runs the production VOD_Data and update_trackers on a fake clock with scene maxStill, passes
the messages through Tracker_Data, Check_Anomaly and ProcessPaths in main.c, and reads the tracker
messages and detections lists they publish and the paths they hand to stitching.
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
main = (APP / "main.c").read_text(encoding="utf-8-sig")
anomaly = "void " + function(main, "Check_Anomaly(cJSON* tracker)")
tracker_data = function(main, "void Tracker_Data(")
paths = "\n".join(function(main, signature) for signature in (
    "static void Path_Add_Box_From(", "static void Path_Add_Box(",
    "static int Path_Tracker_Confidence(", "static void Path_Raise_Confidence(",
    "static void Path_Update_Class(", "cJSON* ProcessPaths(",
))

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
static const char* ACAP_DEVICE_Prop(const char *name) { return strcmp(name, "serial") == 0 ? "SN" : NULL; }
''' + LENS_PAYLOAD + body + r'''

/* What Tracker_Data and Check_Anomaly use of the rest of the app */
#define g_autoptr(type) type*
#undef LOG_WARN
#define LOG_WARN(...) do {} while (0)
static int publishAnomaly = 1, publishTracker = 1, publishPath = 0, publishGeospace = 0;
static const char *anomaly_settings;   /* the lens's "anomaly" settings, NULL for none */
static int alarms;
static void Fire_Anomaly(void) { alarms++; }
static int Lens_Valid(int lens) { return lens == 1; }
static cJSON* Lens_Get(int lens, const char *key) { (void)lens; (void)key; return anomaly_settings ? cJSON_Parse(anomaly_settings) : NULL; }
static cJSON* ACAP_STATUS_Object(const char *group, const char *name) { (void)group; (void)name; return NULL; }
static void ACAP_STATUS_SetObject(const char *group, const char *name, cJSON *data) { (void)group; (void)name; cJSON_Delete(data); }
static cJSON *PathCache, *last_path;   /* the last path that ended */
static void Stitch_Path(cJSON *path) { if (path) { cJSON_Delete(last_path); last_path = path; } }
static double ACAP_DEVICE_Timestamp(void) { return fake_now; }
static int GeoSpace_Active(int lens) { (void)lens; return 0; }
static int GeoSpace_transform(int lens, int x, int y, double *lat, double *lon) { (void)lens; (void)x; (void)y; (void)lat; (void)lon; return 0; }
static int MQTT_Publish_JSON(const char *topic, cJSON *payload, int qos, int retained) {
    (void)topic; (void)qos; (void)retained;
    CHECK(!cJSON_GetObjectItem(payload, "hidden") && !cJSON_GetObjectItem(payload, "resumed"));   /* internal */
    CHECK(!cJSON_GetObjectItem(payload, "entryX") && !cJSON_GetObjectItem(payload, "entryY"));
    return 1;
}
static void Trackers_Snapshot_Keep(cJSON *tracker);
''' + paths + "\n" + anomaly + "\n" + tracker_data + r'''

static int count, active, listed;   /* tracker messages, the last one's active, last list's size */
static double birth, idle, distance;
static char reason[64];   /* the last message's anomaly, empty for none */
static void Trackers_Snapshot_Keep(cJSON *tracker) {
    cJSON *found = cJSON_GetObjectItem(tracker, "anomaly");
    snprintf(reason, sizeof(reason), "%s", found ? found->valuestring : "");
    count++;
    active = cJSON_IsTrue(cJSON_GetObjectItem(tracker, "active"));
    birth = cJSON_GetObjectItem(tracker, "birth")->valuedouble;
    idle = cJSON_GetObjectItem(tracker, "idle")->valuedouble;
    distance = cJSON_GetObjectItem(tracker, "distance")->valuedouble;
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
/* The camera lists the object without a detection that DataQ accepts */
static void unseen(double now) { observe(now, "human", 0, 0, 0, 0, 0, false); }
/* It ends the track */
static void gone(double now) {
    vod_object_t object;
    memset(&object, 0, sizeof(object));
    strcpy(object.id, "1");
    strcpy(object.class_name, "human");
    fake_now = now;
    VOD_Data(1, &object, 1, NULL);
}
static void box(double now, int x, int y, int w, int h) { observe(now, "human", 80, x, y, w, h, true); }
static void timer_at(double now) { fake_now = now; update_trackers(NULL); }
static void configure(const char *json) {
    cJSON *scene = cJSON_Parse(json);
    ObjectDetection_Config(1, scene, NULL);
    cJSON_Delete(scene);
    count = active = listed = alarms = 0;
    cJSON_Delete(last_path);
    last_path = NULL;
}
static int path_points(void) { return cJSON_GetArraySize(cJSON_GetObjectItem(last_path, "path")); }
static double path_point(int i, const char *key) {
    return cJSON_GetObjectItem(cJSON_GetArrayItem(cJSON_GetObjectItem(last_path, "path"), i), key)->valuedouble;
}
/* The same box every 500 ms with the 1 s timer, in (from, to] */
static void hold(double from, double to, int x, int y, int w, int h) {
    for (double now = from + 500; now <= to; now += 500) {
        box(now, x, y, w, h);
        timer_at(now);
    }
}

int main(void) {
    trackerCallback = Tracker_Data;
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

    /* but a score that goes up and down does not keep a thing visible: a rejected box that is
     * off is not compared with one that passes, */
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 460, 400, 50, 200);
    CHECK(count == 1 && active);
    for (int i = 1; i <= 60; i++) {
        if (i % 5 == 0) observe(t + 100 + i * 1000, "human", 40, 460, 390, 50, 210, true);
        else box(t + 100 + i * 1000, 460, 400, 50, 200);
    }
    CHECK(count == 2 && !active && listed == 0);
    /* also when all of its last frames before it was hidden were rejected */
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 460, 400, 50, 200);
    for (int i = 1; i <= 15; i++) observe(t + 100 + i * 1000, "human", 40, 460, 390, 50, 210, true);
    CHECK(count == 2 && !active);
    box(t + 20000, 460, 400, 50, 200);
    CHECK(count == 2 && listed == 0);
    box(t + 20100, 465, 400, 50, 200);
    CHECK(count == 3 && active && birth == t + 20100);

    /* A small movement seen in one kind of frame makes the box of the other kind outdated. It
     * does not show a hidden object later, */
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 410, 400, 50, 200);
    observe(t + 200, "human", 40, 410, 400, 50, 200, true);
    for (int i = 0; i <= 15; i++) observe(t + 300 + i * 1000, "human", 40, 430, 400, 50, 200, true);
    CHECK(count == 2 && !active);
    box(t + 40000, 430, 400, 50, 200);
    CHECK(count == 2 && listed == 0);
    box(t + 40100, 435, 400, 50, 200);
    CHECK(count == 3 && active && birth == t + 40100);
    /* nor keep a visible one */
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 410, 400, 50, 200);
    observe(t + 200, "human", 40, 410, 400, 50, 200, true);
    box(t + 300, 440, 400, 50, 200);
    hold(t + 300, t + 9800, 440, 400, 50, 200);
    CHECK(active);
    observe(t + 10000, "human", 40, 440, 400, 50, 200, true);
    box(t + 10400, 440, 400, 50, 200);
    CHECK(!active);

    /* The first boxes of a new track can be far off while they are rejected. The object starts
     * from the first one that passes, whatever the distance to and between those before it. */
    configure("{\"confidence\":60,\"cog\":1,\"maxStill\":10}");
    observe(t, "human", 40, 400, 340, 50, 200, true);
    observe(t + 100, "human", 40, 480, 300, 50, 200, true);
    box(t + 200, 400, 400, 50, 200);
    hold(t + 200, t + 5200, 400, 400, 50, 200);
    CHECK(count == 0 && listed == 0);
    box(t + 5300, 405, 400, 50, 200);
    CHECK(count == 1 && active && birth == t + 5300);

    /* Time without a detection does not count as still: someone behind another person stays, */
    configure("{\"confidence\":60,\"maxStill\":10}");
    for (int i = 0; i <= 20; i++) box(t + i * 500, 400 + 8 * (i % 2), 400, 50, 200);
    CHECK(count == 1 && active);
    for (int i = 1; i <= 60; i++) {
        unseen(t + 10000 + i * 500);
        timer_at(t + 10000 + i * 500);
        CHECK(active && listed == 1);
    }
    box(t + 40500, 408, 400, 50, 200);
    CHECK(active && listed == 1 && birth == t + 500);
    /* until a detection shows that the box has not moved */
    for (int i = 1; i <= 30; i++) unseen(t + 40500 + i * 500);
    CHECK(active);
    box(t + 56000, 408, 400, 50, 200);
    CHECK(!active);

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

    /* Two small steps cross the idle threshold together. Only the second step belongs
     * to the path that started when the first step made the object visible. */
    configure("{\"confidence\":60,\"maxStill\":120}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 430, 400, 50, 200);
    CHECK(active && idle > 0 && distance == 0);
    box(t + 300, 460, 400, 50, 200);
    CHECK(count == 2 && idle == 0 && birth == t + 100 && distance == 3);

    /* Going far enough from where a small wake started the segment is a movement too, although
     * it leads back past the idle reference. */
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 460, 400, 50, 200);
    box(t + 200, 495, 400, 50, 200);
    hold(t + 200, t + 12200, 495, 400, 50, 200);
    CHECK(count >= 2 && !active);
    box(t + 13000, 500, 400, 50, 200);
    CHECK(active && idle > 10 && distance == 0);
    int woken = count;
    for (int x = 490; x > 450; x -= 10) box(t + 13000 + (500 - x) * 10, x, 400, 50, 200);
    CHECK(count == woken && idle > 10);
    box(t + 13500, 450, 400, 50, 200);
    CHECK(count == woken + 1 && idle == 0 && distance == 5);

    /* Paths: a step that ends idle right next to the birth is no point of its own. The time
     * spent there belongs to the birth position. */
    publishPath = 1;
    configure("{\"confidence\":60,\"maxStill\":10}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 445, 400, 50, 200);
    CHECK(count == 1 && active && idle > 0);
    box(t + 200, 452, 400, 50, 200);
    CHECK(count == 1);
    for (int i = 1; i <= 16; i++) box(t + 200 + i * 500, 452, 400, 50, 200);
    box(t + 8700, 510, 400, 50, 200);
    CHECK(count == 2 && idle == 0 && distance == 6);
    box(t + 9700, 570, 400, 50, 200);
    gone(t + 9800);
    CHECK(!active && path_points() == 3);
    CHECK(path_point(0, "x") == 470 && path_point(0, "d") == 8.6 && path_point(1, "x") == 535);
    CHECK(cJSON_GetObjectItem(last_path, "dwell")->valuedouble == 8.6);
    /* It was never hidden, so stitching may use both ends */
    CHECK(!cJSON_GetObjectItem(last_path, "hidden") && !cJSON_GetObjectItem(last_path, "resumed"));

    /* Stitching is told which end of a path is a hide or a wake from one */
    configure("{\"confidence\":60,\"maxStill\":10}");
    for (int i = 0; i <= 4; i++) box(t + i * 100, 100 + 60 * i, 400, 50, 200);
    hold(t + 400, t + 11400, 340, 400, 50, 200);
    CHECK(!active && path_points() == 4);
    CHECK(cJSON_IsTrue(cJSON_GetObjectItem(last_path, "hidden")) && !cJSON_GetObjectItem(last_path, "resumed"));
    for (int i = 0; i <= 3; i++) box(t + 20000 + i * 100, 345 + 60 * i, 400, 50, 200);
    gone(t + 20400);
    CHECK(!active && path_points() == 4);
    CHECK(cJSON_IsTrue(cJSON_GetObjectItem(last_path, "resumed")) && !cJSON_GetObjectItem(last_path, "hidden"));
    publishPath = 0;

    /* One step per wake keeps a slow walker moving even past maxIdle. */
    configure("{\"confidence\":60,\"maxStill\":10,\"maxIdle\":60}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 460, 400, 50, 200);
    for (int i = 1; i <= 5; i++) {
        double step = t + 100 + i * 15000;
        hold(step - 15000, step - 500, 460 + 30 * (i - 1), 400, 50, 200);
        CHECK(!active && listed == 0);
        box(step, 460 + 30 * i, 400, 50, 200);
        CHECK(active && listed == 1 && birth == step && distance == 0);
        CHECK(i % 2 ? idle > 10 : idle == 0);
    }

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
    /* also when the 1 s timer is the first to run after it. The repeats go on meanwhile. */
    configure("{\"confidence\":60,\"maxStill\":120}");
    box(t, 400, 400, 50, 200);
    box(t + 100, 410, 400, 50, 200);
    clock_error = 6000;
    timer_at(t + 200);
    CHECK(count == 1 && active);
    hold(t + 200, t + 60200, 410, 400, 50, 200);
    CHECK(active && listed == 1 && birth == t + 100);
    clock_error = -3600000;
    int repeats = count;
    hold(t + 60200, t + 70200, 410, 400, 50, 200);
    CHECK(count >= repeats + 4 && active);
    clock_error = 0;

    /* The anomaly areas: hiding is not an exit and waking is not an entry. Here people come and
     * go on the left, and someone rests in the middle. */
    anomaly_settings = "{\"humans\":{\"common\":[{\"x1\":50,\"x2\":200,\"y1\":400,\"y2\":600}],\"settings\":{\"idle\":30}}}";
    /* The first passing box sets both the entry area and the idle clock, even after
     * more than maxIdle spent below the confidence threshold elsewhere. */
    configure("{\"confidence\":60,\"maxStill\":10,\"maxIdle\":10}");
    for (int i = 0; i < 30; i++) observe(t + 500 * i, "human", 40, 400, 400, 50, 200, true);
    box(t + 15000, 100, 400, 50, 200);
    CHECK(count == 0 && listed == 0);
    box(t + 15100, 105, 400, 50, 200);
    CHECK(count == 1 && active && idle == 0.1 && !reason[0] && alarms == 0);

    /* A rejected box inside the entry area cannot mask an invalid entry either. */
    configure("{\"confidence\":60,\"maxStill\":10}");
    observe(t, "human", 40, 100, 400, 50, 200, true);
    box(t + 100, 400, 400, 50, 200);
    box(t + 200, 405, 400, 50, 200);
    CHECK(active && strcmp(reason, "Invalid entry") == 0);

    configure("{\"confidence\":60,\"maxStill\":10}");
    for (int i = 0; i <= 10; i++) box(t + i * 100, 100 + 40 * i, 400, 50, 200);
    CHECK(active && !reason[0]);
    hold(t + 1000, t + 21000, 500, 400, 50, 200);
    CHECK(!active && listed == 0 && !reason[0]);
    /* Nor does the time it was hidden raise an idle anomaly when it wakes, */
    box(t + 61000, 505, 400, 50, 200);
    CHECK(active && idle > 59 && !reason[0]);
    timer_at(t + 63000);
    CHECK(active && !reason[0] && alarms == 0);
    /* but being idle in view does */
    for (int i = 1; i <= 35; i++) box(t + 61000 + i * 1000, 505 + 5 * (i % 2), 400, 50, 200);
    timer_at(t + 98000);
    CHECK(active && strncmp(reason, "Idle", 4) == 0 && alarms > 0);
    /* Leaving in the middle is still an invalid exit, */
    gone(t + 98500);
    CHECK(!active && strcmp(reason, "Invalid exit") == 0);
    /* and so is first being seen there an invalid entry */
    box(t + 99000, 500, 400, 50, 200);
    box(t + 99100, 505, 400, 50, 200);
    CHECK(active && strcmp(reason, "Invalid entry") == 0);
    /* The direction is the one since it came into view, not since it woke */
    anomaly_settings = "{\"humans\":{\"settings\":{\"horizontal\":\"Right\",\"vertical\":\"Down\"}}}";
    configure("{\"confidence\":60,\"maxStill\":10}");
    for (int i = 0; i <= 10; i++) box(t + i * 100, 100 + 40 * i, 300 + 10 * i, 50, 200);
    hold(t + 1000, t + 13000, 500, 400, 50, 200);
    CHECK(!active);
    box(t + 14000, 505, 405, 50, 200);
    hold(t + 14000, t + 18000, 500, 400, 50, 200);
    CHECK(active && !reason[0] && alarms == 0);
    box(t + 18100, 90, 400, 50, 200);
    CHECK(strcmp(reason, "Wrong way") == 0);
    anomaly_settings = "{\"humans\":{\"common\":[{\"x1\":50,\"x2\":200,\"y1\":400,\"y2\":600}],\"settings\":{\"idle\":30}}}";

    /* An object that maxIdle hides exits and enters as before */
    configure("{\"confidence\":60,\"maxIdle\":10}");
    for (int i = 0; i <= 10; i++) box(t + i * 100, 100 + 40 * i, 400, 50, 200);
    hold(t + 1000, t + 21000, 500, 400, 50, 200);
    CHECK(!active && strcmp(reason, "Invalid exit") == 0);
    box(t + 22000, 560, 400, 50, 200);
    CHECK(active && strcmp(reason, "Invalid entry") == 0);
    anomaly_settings = NULL;
    cJSON_Delete(last_path);
    cJSON_Delete(PathCache);

    puts("PASS: still objects stay hidden, and small box movements show and keep the others.");
    return 0;
}
''', sources=("cJSON.c",))
