"""Each lens of a multilens camera is tracked, stitched and counted on its own. python tests/test_multilens.py

Lens ids themselves (track id * 10 + lens - 1) are covered by test_vod_drop.py.
"""
from native_harness import APP, GLIB_STUBS, LENS_PAYLOAD, function, run

PREAMBLE = r'''
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)
#define LOG(...) do {} while (0)
#define LOG_WARN(...) do {} while (0)
#define LOG_TRACE(...) do {} while (0)
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
''' + GLIB_STUBS + LENS_PAYLOAD

# ---------------------------------------------------------------------------
# ObjectDetection: a frame of one lens never touches another lens's objects,
# and each lens filters with its own scene.
# ---------------------------------------------------------------------------
source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
start_marker = "#define LOG_TRACE(fmt, args...) {}"
start = source.index(start_marker) + len(start_marker)
body = source[start:source.index("int ObjectDetection_Init(")]
clock = function(source, "static double get_epoch_ms(")
body = body.replace(clock, "static double fake_now;\nstatic double get_epoch_ms() { return fake_now; }")
body = body.replace(function(source, "static double get_monotonic_ms("),
                    "static double get_monotonic_ms() { return fake_now; }")

run(PREAMBLE + r'''
#include "ObjectDetection.h"
#include "VOD.h"
static const char* ACAP_DEVICE_Prop(const char *name) { (void)name; return NULL; }
''' + body + r'''

/* What reached main.c: "D<lens>:id,id, " per list, "T<lens>:<id><+ move|- exit|~ repeat> " per tracker.
 * A tracker carries "lens": lens - 1, as every payload does. */
static char seen[4096];
static int has(const char *text) { return strstr(seen, text) != NULL; }
static void on_detections(cJSON *list, int lens) {
    char entry[16];
    snprintf(entry, sizeof(entry), "D%d:", lens);
    strcat(seen, entry);
    cJSON *item;
    cJSON_ArrayForEach(item, list) {
        strcat(seen, cJSON_GetObjectItem(item, "id")->valuestring);
        strcat(seen, ",");
    }
    strcat(seen, " ");
    cJSON_Delete(list);
}
static void on_tracker(cJSON *tracker, int timer) {
    char entry[64];
    cJSON *lens = cJSON_GetObjectItem(tracker, "lens");
    snprintf(entry, sizeof(entry), "T%d:%s%s ", lens ? lens->valueint + 1 : 0,
             cJSON_GetObjectItem(tracker, "id")->valuestring,
             timer ? "~" : cJSON_IsTrue(cJSON_GetObjectItem(tracker, "active")) ? "+" : "-");
    strcat(seen, entry);
    cJSON_Delete(tracker);
}

static void frame(int lens, double now, const char *id, int x) {
    vod_object_t object;
    memset(&object, 0, sizeof(object));
    strncpy(object.id, id, sizeof(object.id) - 1);
    strncpy(object.class_name, "human", sizeof(object.class_name) - 1);
    object.confidence = 80;
    object.x = x; object.y = 400; object.w = 50; object.h = 100;
    object.active = true;
    object.updated = true;
    fake_now = now;
    seen[0] = 0;
    VOD_Data(lens, &object, 1, NULL);
}
static void empty_frame(int lens, double now) {
    fake_now = now;
    seen[0] = 0;
    VOD_Data(lens, NULL, 0, NULL);
}
static void configure(int lens, const char *json) {
    cJSON *scene = cJSON_Parse(json);
    seen[0] = 0;
    ObjectDetection_Config(lens, scene, lens == 1 ? "16:9" : "4:3");
    cJSON_Delete(scene);
}

int main(void) {
    detectionsCallback = on_detections;
    trackerCallback = on_tracker;
    const double t = 1000000;

    /* Lens 2 only looks at the left half of its view */
    configure(1, "{\"confidence\":60}");
    configure(2, "{\"confidence\":60,\"aoi_polygon\":[{\"x\":0,\"y\":0},{\"x\":500,\"y\":0},"
                 "{\"x\":500,\"y\":1000},{\"x\":0,\"y\":1000}]}");
    CHECK(fabs(g_lens[1].aspect - 16.0 / 9.0) < 1e-9 && fabs(g_lens[2].aspect - 4.0 / 3.0) < 1e-9);

    frame(1, t, "570", 700);                         /* right half: lens 1 has no AOI */
    CHECK(has("D1:570, ") && has("T1:570+ "));
    frame(2, t + 100, "571", 700);                   /* right half: outside lens 2's AOI */
    CHECK(strcmp(seen, "D2: ") == 0);                /* neither listed nor tracked, nor lens 1's object */
    frame(2, t + 200, "581", 100);                   /* left half: inside it */
    CHECK(has("D2:581, ") && has("T2:581+ ") && !has("570"));

    /* An empty frame of one lens does not end or list another lens's objects */
    empty_frame(2, t + 300);
    CHECK(has("D2:581, ") && !has("570") && !has("T"));
    empty_frame(1, t + 400);
    CHECK(has("D1:570, ") && !has("581") && !has("T"));
    frame(1, t + 500, "570", 800);                   /* moves: still the same lens-1 track */
    CHECK(has("D1:570, ") && has("T1:570+ ") && !has("581"));

    /* Editing lens 2's scene ends lens 2's objects only */
    configure(2, "{\"confidence\":60}");
    CHECK(has("T2:581- ") && !has("570"));
    frame(2, t + 600, "571", 700);                   /* lens 2's new scene has no AOI */
    CHECK(has("T2:571+ ") && !has("570"));

    /* The repeat timer serves every lens, each message with its own lens */
    fake_now = t + 3000;
    seen[0] = 0;
    update_trackers(NULL);
    CHECK(has("T1:570~ ") && has("T2:571~ "));

    /* A reset ends the objects of every lens */
    seen[0] = 0;
    ObjectDetection_Reset();
    CHECK(has("T1:570- ") && has("T2:571- "));

    /* No lens 0 or past the maximum */
    frame(0, t + 4000, "50", 100);
    frame(VOD_MAX_LENSES + 1, t + 4000, "51", 100);
    CHECK(seen[0] == 0);

    puts("PASS: per-lens caches, scenes, empty frames, resets and repeats.");
    return 0;
}
''', sources=("cJSON.c",))

# ---------------------------------------------------------------------------
# Stitch: paths of different lenses never merge, however well they line up.
# ---------------------------------------------------------------------------
stitch_source = (APP / "Stitch.c").read_text(encoding="utf-8-sig")
stitch = stitch_source[stitch_source.index("#define STITCH_HOLD_TIMEOUT_MULTIPLIER"):stitch_source.index("int  Stitch_Init(")]

run(PREAMBLE + r'''
#define LENS_MAX 8
typedef void (*stitch_callback)(cJSON*);
typedef struct { int unused; } GTimer;
static GTimer* g_timer_new(void) { return calloc(1, sizeof(GTimer)); }
static void g_timer_destroy(GTimer *timer) { free(timer); }
static int timeouts = 0;
static guint g_timeout_add_seconds(guint seconds, GSourceFunc function, gpointer data) {
    (void)seconds; (void)function; (void)data; return ++timeouts;
}
static gboolean g_source_remove_by_user_data(gpointer data) { (void)data; return TRUE; }
/* off_main: called from another thread, so the main loop runs the function later */
static int off_main = 0;
static GSourceFunc deferred_function = NULL;
static gpointer deferred_data = NULL;
static void invoke_on_main(void *context, GSourceFunc function, gpointer data) {
    (void)context;
    if (!off_main) { function(data); return; }
    CHECK(!deferred_function);
    deferred_function = function;
    deferred_data = data;
}
#define g_main_context_invoke invoke_on_main
''' + stitch + r'''

static cJSON *published[8];
static int count = 0;
static void publish(cJSON *path) { CHECK(count < 8); published[count++] = path; }

/* A walk along y = 500 from x0 to x1 in three points, from second t0 to t0 + 2.
 * lens 0: a path without "lens"; lens N has "lens": N-1 */
static cJSON* walk(int lens, int x0, int x1, double t0) {
    cJSON *path = cJSON_CreateObject();
    cJSON_AddStringToObject(path, "class", "Human");
    cJSON_AddNumberToObject(path, "confidence", 80);
    cJSON_AddNumberToObject(path, "timestamp", t0 * 1000);
    if (lens) cJSON_AddNumberToObject(path, "lens", lens - 1);
    cJSON *points = cJSON_AddArrayToObject(path, "path");
    for (int i = 0; i < 3; i++) {
        cJSON *point = cJSON_CreateObject();
        cJSON_AddNumberToObject(point, "x", x0 + (x1 - x0) * i / 2);
        cJSON_AddNumberToObject(point, "y", 500);
        cJSON_AddNumberToObject(point, "d", 1);
        cJSON_AddNumberToObject(point, "t", t0 + i);
        cJSON_AddItemToArray(points, point);
    }
    return path;
}
static int lens_of(cJSON *path) { cJSON *lens = cJSON_GetObjectItem(path, "lens"); return lens ? lens->valueint + 1 : 1; }

int main(void) {
    stitch_publish = publish;
    cJSON *settings = cJSON_Parse("{\"active\":true,\"x1\":250,\"x2\":750,\"y1\":250,\"y2\":750,"
                                  "\"duration\":5,\"angle_threshold\":40}");
    Stitch_Settings(1, settings);
    Stitch_Settings(2, settings);

    /* Lens 1 (no "lens": lens 1) walks into the stitch area and is lost there */
    Stitch_Path(walk(0, 100, 400, 1));
    /* Lens 2 sees someone come out of the same area, right after, same heading */
    Stitch_Path(walk(2, 450, 900, 4));
    CHECK(count == 0 && g_list_length(held_paths) == 2);

    /* Lens 1's own re-emergence stitches to lens 1's path */
    Stitch_Path(walk(1, 450, 900, 4));
    CHECK(count == 1 && cJSON_IsTrue(cJSON_GetObjectItem(published[0], "stitched")));
    CHECK(cJSON_GetArraySize(cJSON_GetObjectItem(published[0], "path")) == 6);
    CHECK(g_list_length(held_paths) == 1);

    /* Someone hidden by maxStill is still in view, so the path of a passer-by is not a
     * re-emergence, whichever ends first. */
    cJSON *passer = walk(3, 450, 900, 4), *hidden = walk(3, 100, 400, 1);
    Stitch_Settings(3, settings);
    cJSON_AddTrueToObject(hidden, "hidden");
    Stitch_Path(passer);
    CHECK(count == 1 && g_list_length(held_paths) == 2);
    Stitch_Path(hidden);
    CHECK(count == 2 && published[1] == hidden && !cJSON_GetObjectItem(hidden, "stitched"));
    /* Nor does someone who moves again come out from behind anything */
    cJSON *resumed = walk(3, 450, 900, 24);
    cJSON_AddTrueToObject(resumed, "resumed");
    Stitch_Path(walk(3, 100, 400, 21));
    Stitch_Path(resumed);
    CHECK(count == 3 && published[2] == resumed && !cJSON_GetObjectItem(resumed, "stitched"));
    /* The other end of such a path still stitches: lost behind something, then resting in view */
    cJSON *rested = walk(3, 450, 600, 24);
    cJSON_AddTrueToObject(rested, "hidden");
    Stitch_Path(rested);
    CHECK(count == 4 && cJSON_IsTrue(cJSON_GetObjectItem(published[3], "stitched")));
    CHECK(cJSON_IsTrue(cJSON_GetObjectItem(published[3], "hidden")));   /* published, not held for more */
    CHECK(cJSON_GetArraySize(cJSON_GetObjectItem(published[3], "path")) == 6);
    Stitch_Settings(3, settings);   /* releases the passer-by */
    CHECK(count == 5 && published[4] == passer && g_list_length(held_paths) == 1);
    for (int i = 1; i < count; i++) cJSON_Delete(published[i]);
    count = 1;

    /* New lens 2 settings release lens 2's held path as it was, and leave lens 1 alone */
    Stitch_Path(walk(1, 100, 400, 20));
    CHECK(g_list_length(held_paths) == 2);
    Stitch_Settings(2, settings);
    CHECK(count == 2 && lens_of(published[1]) == 2 && !cJSON_GetObjectItem(published[1], "stitched"));
    CHECK(g_list_length(held_paths) == 1 && lens_of(((StitchHeldPath*)held_paths->data)->path) == 1);

    /* Each lens has its own area: lens 2's covers the right edge only */
    cJSON *right = cJSON_Parse("{\"active\":true,\"x1\":800,\"x2\":1000,\"y1\":0,\"y2\":1000}");
    Stitch_Settings(2, right);
    Stitch_Path(walk(2, 100, 400, 30));               /* inside lens 1's area, not lens 2's */
    CHECK(count == 3 && lens_of(published[2]) == 2);
    CHECK(stitch_cfg[1].x1 == 250 && stitch_cfg[2].x1 == 800);

    Stitch_Settings(1, settings);
    CHECK(count == 4 && held_paths == NULL);

    /* Settings saved on the FastCGI thread wait for the main loop. A hold timeout
     * dispatched first still owns its path; the settings then find nothing to release. */
    Stitch_Path(walk(1, 100, 400, 50));
    CHECK(count == 4 && g_list_length(held_paths) == 1);
    off_main = 1;
    CHECK(Stitch_Settings(1, right));
    off_main = 0;
    CHECK(deferred_function && count == 4 && g_list_length(held_paths) == 1 && stitch_cfg[1].x1 == 250);
    publish_timeout_cb(held_paths->data);
    CHECK(count == 5 && held_paths == NULL);
    deferred_function(deferred_data);
    CHECK(count == 5 && held_paths == NULL && stitch_cfg[1].x1 == 800);

    for (int i = 0; i < count; i++) cJSON_Delete(published[i]);
    cJSON_Delete(settings);
    cJSON_Delete(right);
    puts("PASS: stitch holds, matches and releases paths per lens, and applies settings on the main loop.");
    return 0;
}
''', sources=("cJSON.c",))

# ---------------------------------------------------------------------------
# Occupancy: an area counts only its own lens; a lens without areas counts
# its whole frame under its own status key.
# ---------------------------------------------------------------------------
main = (APP / "main.c").read_text(encoding="utf-8-sig")


def between(text, first, last):
    begin = text.index(first)
    return text[begin:text.index(last, begin)]


occupancy = (between(main, "/* ── Multi-area occupancy", "/* Attach a nested")
             + between(main, "/* ── Occupancy helpers", "/* Per lens: whether its last list was empty"))

run(PREAMBLE + r'''
#define LENS_MAX 8
static int Lens_Valid(int lens) { return lens >= 1 && lens <= LENS_MAX; }
static cJSON *settings;
static void ACAP_Settings_Lock(void) {}
static void ACAP_Settings_Unlock(void) {}
static cJSON* ACAP_Get_Config(const char *name) { return strcmp(name, "settings") == 0 ? settings : NULL; }
static double now_ms = 1000;
static double ACAP_DEVICE_Timestamp(void) { return now_ms; }
static const char* ACAP_DEVICE_Prop(const char *name) { (void)name; return "SERIAL"; }
static cJSON* ObjectDetection_Labels(void) { return NULL; }
static guint g_timeout_add_seconds(guint seconds, GSourceFunc function, gpointer data) {
    (void)seconds; (void)function; (void)data; return 1;
}
static gboolean g_source_remove(guint id) { (void)id; return TRUE; }

/* "<topic>@<lens>=<counter> " per publish (the payload has "lens": lens - 1), "<key>=<counter> " per status update */
static char published[2048], status[2048];
static void MQTT_Publish_JSON(const char *topic, cJSON *payload, int qos, int retained) {
    (void)qos; (void)retained;
    char *counter = cJSON_PrintUnformatted(cJSON_GetObjectItem(payload, "occupancy"));
    char entry[256];
    snprintf(entry, sizeof(entry), "%s@%d=%s ", topic, cJSON_GetObjectItem(payload, "lens")->valueint + 1, counter);
    strcat(published, entry);
    cJSON_free(counter);
}
static void ACAP_STATUS_SetObject(const char *group, const char *key, cJSON *value) {
    CHECK(strcmp(group, "occupancy") == 0);
    char *json = cJSON_PrintUnformatted(strncmp(key, "area_", 5) == 0 ? cJSON_GetObjectItem(value, "counter") : value);
    char entry[256];
    snprintf(entry, sizeof(entry), "%s=%s ", key, json);
    strcat(status, entry);
    cJSON_free(json);
}
''' + occupancy + r'''

/* People at x = cx, y = 500, settled long enough to count */
static cJSON* people(const char *cls, int n, const int *cx) {
    cJSON *list = cJSON_CreateArray();
    for (int i = 0; i < n; i++) {
        cJSON *item = cJSON_CreateObject();
        cJSON_AddStringToObject(item, "class", cls);
        cJSON_AddNumberToObject(item, "age", 5);
        cJSON_AddNumberToObject(item, "idle", 0);
        cJSON_AddNumberToObject(item, "cx", cx[i]);
        cJSON_AddNumberToObject(item, "cy", 500);
        cJSON_AddItemToArray(list, item);
    }
    return list;
}
static void process(cJSON *list, int lens) {
    published[0] = status[0] = 0;
    ProcessOccupancy(list, lens);
    cJSON_Delete(list);
}
static void load(const char *json) {
    cJSON_Delete(settings);
    settings = cJSON_Parse(json);
    CHECK(settings);
    Occupancy_Load_Areas();
}

#define LEFT  "[{\"x\":0,\"y\":0},{\"x\":500,\"y\":0},{\"x\":500,\"y\":1000},{\"x\":0,\"y\":1000}]"
#define RIGHT "[{\"x\":500,\"y\":0},{\"x\":1000,\"y\":0},{\"x\":1000,\"y\":1000},{\"x\":500,\"y\":1000}]"
#define COMMON "\"stationary\":true,\"moving\":true,\"ageThreshold\":1,\"idleThreshold\":3,\"holdTime\":0"

int main(void) {
    const int both[] = { 100, 700 }, left[] = { 100 };

    /* Door was drawn before multilens support (lens 1), Yard on lens 2, and one on a lens that cannot exist */
    load("{\"occupancy\":{" COMMON ",\"publishMode\":\"on_change\",\"areas\":["
         "{\"id\":1,\"name\":\"Door\",\"polygon\":" LEFT "},"
         "{\"id\":2,\"name\":\"Yard\",\"lens\":2,\"polygon\":" RIGHT "},"
         "{\"id\":3,\"name\":\"Nowhere\",\"lens\":12,\"polygon\":" LEFT "}]}}");
    CHECK(g_area_count == 2 && g_areas[0].lens == 1 && g_areas[1].lens == 2);

    process(people("Human", 2, both), 1);
    CHECK(strcmp(published, "occupancy/SERIAL/Door@1={\"Human\":1} ") == 0);
    CHECK(strcmp(status, "area_1={\"Human\":1} ") == 0);
    process(people("Human", 2, both), 2);
    CHECK(strcmp(published, "occupancy/SERIAL/Yard@2={\"Human\":1} ") == 0);
    CHECK(strcmp(status, "area_2={\"Human\":1} ") == 0);

    /* Lens 3 has no areas: its whole frame, under its own status key */
    process(people("Car", 2, both), 3);
    CHECK(strcmp(published, "occupancy/SERIAL@3={\"Car\":2} ") == 0);
    CHECK(strcmp(status, "counter_3={\"Car\":2} ") == 0);
    /* Editing lens 2 must preserve both lens 3's last count and lens 1's area. */
    cJSON* areas = cJSON_GetObjectItem(cJSON_GetObjectItem(settings, "occupancy"), "areas");
    cJSON* yard = cJSON_GetArrayItem(areas, 1);
    cJSON_SetValuestring(cJSON_GetObjectItem(yard, "name"), "Gate");
    Occupancy_Load_Areas();
    process(people("Car", 0, NULL), 3);
    CHECK(strcmp(published, "occupancy/SERIAL@3={\"Car\":0} ") == 0);

    /* Lens 3 never touched lens 1's count: an unchanged lens 1 publishes nothing */
    process(people("Human", 2, both), 1);
    CHECK(published[0] == 0 && status[0] == 0);
    process(people("Human", 1, left), 9);            /* not a lens */
    CHECK(published[0] == 0 && status[0] == 0);

    /* A quiet lens delivers empty frames until its pending decrease matures. */
    process(people("Human", 2, both), 2);
    CHECK(strcmp(published, "occupancy/SERIAL/Gate@2={\"Human\":1} ") == 0);
    cJSON* occ = cJSON_GetObjectItem(settings, "occupancy");
    cJSON_SetNumberValue(cJSON_GetObjectItem(occ, "holdTime"), 3);
    process(people("Human", 0, NULL), 2);
    CHECK(published[0] == 0);
    now_ms += 3000;
    process(people("Human", 0, NULL), 2);
    CHECK(strcmp(published, "occupancy/SERIAL/Gate@2={\"Human\":0} ") == 0);

    /* Periodic, no areas: each lens averages its own frames; lens 1 keeps the old status key */
    load("{\"occupancy\":{" COMMON ",\"publishMode\":\"periodic\",\"periodicInterval\":1,\"areas\":[]}}");
    CHECK(g_area_count == 0 && g_occ_periodic);
    process(people("Human", 2, both), 1);
    CHECK(published[0] == 0 && strcmp(status, "counter={\"Human\":2} ") == 0);
    areas = cJSON_GetObjectItem(cJSON_GetObjectItem(settings, "occupancy"), "areas");
    cJSON_AddItemToArray(areas, cJSON_Parse("{\"id\":4,\"name\":\"Side\",\"lens\":4,\"polygon\":" RIGHT "}"));
    Occupancy_Load_Areas();
    process(people("Human", 1, left), 1);
    process(people("Car", 1, left), 2);
    CHECK(strcmp(status, "counter_2={\"Car\":1} ") == 0);
    published[0] = status[0] = 0;
    periodic_occupancy_cb(NULL);
    CHECK(strcmp(published, "occupancy/SERIAL@1={\"Human\":1.5} occupancy/SERIAL@2={\"Car\":1} ") == 0);
    CHECK(strcmp(status, "counter={\"Human\":1.5} counter_2={\"Car\":1} ") == 0);
    published[0] = 0;
    periodic_occupancy_cb(NULL);                      /* nothing new to average */
    CHECK(published[0] == 0);

    puts("PASS: occupancy areas count their own lens; each lens without areas counts its whole frame.");
    return 0;
}
''', sources=("cJSON.c",))
