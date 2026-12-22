"""Tracker messages carry the confidence the object passed the scene filter with. python tests/test_max_confidence.py

Runs the production VOD_Data and update_trackers on a fake clock with a minimal GLib, and reads
the tracker messages they publish.
"""
from native_harness import APP, LENS_PAYLOAD, function, run

source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")
start_marker = "#define LOG_TRACE(fmt, args...) {}"
start = source.index(start_marker) + len(start_marker)
body = source[start:source.index("int ObjectDetection_Init(")]
clock = function(source, "static double get_epoch_ms(")
body = body.replace(clock, "static double fake_now;\nstatic double get_epoch_ms() { return fake_now; }")
body = body.replace(function(source, "static double get_monotonic_ms("),
                    "static double get_monotonic_ms() { return fake_now; }")
main = (APP / "main.c").read_text(encoding="utf-8-sig")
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

/* Minimal GLib: a list-backed hash table, lists, a queue, a no-op mutex, and a main context
 * that runs invoked functions at once. */
typedef int gboolean;
typedef void* gpointer;
typedef const void* gconstpointer;
typedef unsigned int guint;
#define TRUE 1
#define FALSE 0
typedef guint (*GHashFunc)(gconstpointer);
typedef gboolean (*GEqualFunc)(gconstpointer, gconstpointer);
typedef void (*GDestroyNotify)(gpointer);
typedef gboolean (*GSourceFunc)(gpointer);
#define G_SOURCE_REMOVE 0
typedef struct HashNode { void *key, *value; struct HashNode *next; } HashNode;
typedef struct { HashNode *head; GEqualFunc equal; GDestroyNotify free_key, free_value; } GHashTable;
typedef struct { GHashTable *table; HashNode *current, *next; } GHashTableIter;
static guint g_str_hash(gconstpointer key) { (void)key; return 0; }
static gboolean g_str_equal(gconstpointer a, gconstpointer b) { return strcmp(a, b) == 0; }
static GHashTable* g_hash_table_new_full(GHashFunc hash, GEqualFunc equal, GDestroyNotify free_key, GDestroyNotify free_value) {
    (void)hash;
    GHashTable *table = calloc(1, sizeof(GHashTable));
    table->equal = equal; table->free_key = free_key; table->free_value = free_value;
    return table;
}
static void free_node(GHashTable *table, HashNode *node) {
    if (table->free_key) table->free_key(node->key);
    if (table->free_value) table->free_value(node->value);
    free(node);
}
static void unlink_node(GHashTable *table, HashNode *node) {
    HashNode **link = &table->head;
    while (*link != node) link = &(*link)->next;
    *link = node->next;
}
static gpointer g_hash_table_lookup(GHashTable *table, gconstpointer key) {
    for (HashNode *node = table->head; node; node = node->next)
        if (table->equal(node->key, key)) return node->value;
    return NULL;
}
static gboolean g_hash_table_insert(GHashTable *table, gpointer key, gpointer value) {
    HashNode *node = calloc(1, sizeof(HashNode));
    node->key = key; node->value = value; node->next = table->head;
    table->head = node;
    return TRUE;
}
static gboolean g_hash_table_remove(GHashTable *table, gconstpointer key) {
    for (HashNode *node = table->head; node; node = node->next) {
        if (table->equal(node->key, key)) { unlink_node(table, node); free_node(table, node); return TRUE; }
    }
    return FALSE;
}
static void g_hash_table_destroy(GHashTable *table) {
    while (table->head) { HashNode *node = table->head; table->head = node->next; free_node(table, node); }
    free(table);
}
static void g_hash_table_iter_init(GHashTableIter *iter, GHashTable *table) {
    iter->table = table; iter->current = NULL; iter->next = table->head;
}
static gboolean g_hash_table_iter_next(GHashTableIter *iter, gpointer *key, gpointer *value) {
    if (!iter->next) return FALSE;
    iter->current = iter->next; iter->next = iter->current->next;
    if (key) *key = iter->current->key;
    if (value) *value = iter->current->value;
    return TRUE;
}
static void g_hash_table_iter_remove(GHashTableIter *iter) {
    unlink_node(iter->table, iter->current); free_node(iter->table, iter->current); iter->current = NULL;
}
typedef struct _GList { void *data; struct _GList *next, *prev; } GList;
static GList* g_list_prepend(GList *list, void *data) {
    GList *node = calloc(1, sizeof(GList));
    node->data = data; node->next = list;
    if (list) list->prev = node;
    return node;
}
static GList* g_list_reverse(GList *list) {
    GList *last = NULL;
    while (list) { last = list; list = last->next; last->next = last->prev; last->prev = list; }
    return last;
}
static void g_list_free(GList *list) { while (list) { GList *next = list->next; free(list); list = next; } }
typedef struct { GList *head, *tail; unsigned length; } GQueue;
#define G_QUEUE_INIT { NULL, NULL, 0 }
static void g_queue_push_tail(GQueue *q, void *data) {
    GList *node = calloc(1, sizeof(GList));
    node->data = data; node->prev = q->tail;
    if (q->tail) q->tail->next = node; else q->head = node;
    q->tail = node; q->length++;
}
static void* g_queue_pop_head(GQueue *q) {
    GList *node = q->head;
    if (!node) return NULL;
    void *data = node->data;
    q->head = node->next;
    if (q->head) q->head->prev = NULL; else q->tail = NULL;
    q->length--; free(node);
    return data;
}
typedef struct { int locked; } GMutex;
static void g_mutex_lock(GMutex *m) { CHECK(!m->locked); m->locked = 1; }
static void g_mutex_unlock(GMutex *m) { CHECK(m->locked); m->locked = 0; }
static void g_main_context_invoke(void *context, GSourceFunc function, gpointer data) { (void)context; function(data); }
static const char* ACAP_DEVICE_Prop(const char *name) { (void)name; return NULL; }
''' + LENS_PAYLOAD + body + r'''

static cJSON *PathCache;
static double ACAP_DEVICE_Timestamp(void) { return fake_now; }
static int GeoSpace_transform(int lens, int x, int y, double *lat, double *lon) { return 0; }
''' + paths + r'''

typedef struct {
    char id[32], label[64];
    int timer, active, confidence, max_confidence, class_confidence, cx, directions;
    double birth, timestamp, speed, max_speed;
} message_t;
static message_t messages[64];
static int count = 0;
static void capture(cJSON *tracker, int timer) {
    CHECK(count < 64);
    message_t *m = &messages[count++];
    m->timer = timer;
    strncpy(m->id, cJSON_GetObjectItem(tracker, "id")->valuestring, sizeof(m->id) - 1);
    strncpy(m->label, cJSON_GetObjectItem(tracker, "class")->valuestring, sizeof(m->label) - 1);
    m->active = cJSON_IsTrue(cJSON_GetObjectItem(tracker, "active"));
    m->confidence = cJSON_GetObjectItem(tracker, "confidence")->valueint;
    cJSON *max = cJSON_GetObjectItem(tracker, "maxConfidence");
    m->max_confidence = max ? max->valueint : -1;
    m->birth = cJSON_GetObjectItem(tracker, "birth")->valuedouble;
    m->cx = cJSON_GetObjectItem(tracker, "cx")->valueint;
    m->directions = cJSON_GetObjectItem(tracker, "directions")->valueint;
    m->speed = cJSON_GetObjectItem(tracker, "speed")->valuedouble;
    m->max_speed = cJSON_GetObjectItem(tracker, "maxSpeed")->valuedouble;
    m->timestamp = cJSON_GetObjectItem(tracker, "timestamp")->valuedouble;
    cJSON *class_peak = cJSON_GetObjectItem(tracker, "classConfidence");
    m->class_confidence = class_peak ? class_peak->valueint : -1;
    cJSON_Delete(tracker);
}

static cJSON *completed_paths;
static void capture_paths(cJSON *tracker, int timer) {
    if (!timer) {
        cJSON *path = ProcessPaths(tracker);
        if (path) cJSON_AddItemToArray(completed_paths, path);
    }
    capture(tracker, timer);
}

static void classified_frame_at(double now, const char *id, float confidence, int x, int y, bool updated,
                                const char *class_name, char *vehicle_type) {
    vod_object_t object;
    memset(&object, 0, sizeof(object));
    strncpy(object.id, id, sizeof(object.id) - 1);
    strncpy(object.class_name, class_name, sizeof(object.class_name) - 1);
    vod_attribute_t subtype = { "vehicle_type", vehicle_type };
    if (vehicle_type) {
        object.attributes = &subtype;
        object.num_attributes = 1;
    }
    object.confidence = confidence;
    object.x = x; object.y = y; object.w = 50; object.h = 100;
    object.active = true;
    object.updated = updated;
    fake_now = now;
    VOD_Data(1, &object, 1, NULL);
}
static void frame_at(double now, const char *id, float confidence, int x, int y, bool updated) {
    classified_frame_at(now, id, confidence, x, y, updated, "human", NULL);
}
static void end_at(double now, const char *id) {
    vod_object_t object = {0};
    strncpy(object.id, id, sizeof(object.id) - 1);
    fake_now = now;
    VOD_Data(1, &object, 1, NULL);
}
static void timer_at(double now) { fake_now = now; update_trackers(NULL); }
static void configure(const char *json) {
    cJSON *scene = cJSON_Parse(json);
    ObjectDetection_Config(1, scene, NULL);
    cJSON_Delete(scene);   /* the lens keeps its own copy of the ignore list */
    count = 0;
}

int main(void) {
    trackerCallback = capture;
    const double t = 1000000;

    configure("{\"confidence\":60}");

    /* Passes on a still frame: that frame is not published, and the timer then sends the
     * latest frame's confidence. maxConfidence still shows the pass. */
    frame_at(t, "1", 40, 400, 400, true);
    frame_at(t + 100, "1", 65, 400, 400, true);
    frame_at(t + 200, "1", 45, 400, 400, true);
    CHECK(count == 0);
    timer_at(t + 1000);
    CHECK(count == 1 && messages[0].active);
    CHECK(messages[0].confidence == 45);
    CHECK(messages[0].max_confidence == 65);

    /* A listed repeat keeps it; a higher score raises it; a lower one does not lower it */
    frame_at(t + 1100, "1", 0, 400, 400, false);
    timer_at(t + 3000);
    CHECK(count == 2 && messages[1].confidence == 45 && messages[1].max_confidence == 65);
    frame_at(t + 3100, "1", 72, 400, 400, true);
    frame_at(t + 3200, "1", 30, 400, 400, true);
    timer_at(t + 5000);
    CHECK(count == 3 && messages[2].confidence == 30 && messages[2].max_confidence == 72);

    /* Passing at birth publishes at once with the passing score */
    count = 0;
    frame_at(t + 5100, "2", 80, 100, 100, true);
    CHECK(count == 1 && messages[0].confidence == 80 && messages[0].max_confidence == 80);

    /* Only frames that pass the scene filter raise it: not one in an exclusion zone */
    configure("{\"confidence\":60,\"exclusions\":[{\"polygon\":[{\"x\":600,\"y\":0},{\"x\":1000,\"y\":0},"
              "{\"x\":1000,\"y\":1000},{\"x\":600,\"y\":1000}]}]}");
    frame_at(t + 5150, "6", 62, 400, 400, true);
    CHECK(count == 1 && messages[0].max_confidence == 62);
    frame_at(t + 5250, "6", 97, 700, 400, true);    /* center 725: excluded */
    CHECK(count == 2 && messages[1].confidence == 97 && messages[1].max_confidence == 62);
    CHECK(messages[1].class_confidence == 62);
    /* A movement reports the frame it moved in, with this frame's position and time */
    CHECK(messages[1].cx == 725 && messages[1].timestamp == t + 5250 && messages[1].timer == 0);
    frame_at(t + 5350, "6", 40, 400, 400, true);    /* moves back */
    CHECK(count == 3 && messages[2].confidence == 40 && messages[2].max_confidence == 62);
    CHECK(messages[2].cx == 425 && messages[2].timestamp == t + 5350);
    timer_at(t + 7000);
    CHECK(count == 4 && messages[3].confidence == 40 && messages[3].max_confidence == 62);
    configure("{\"confidence\":60}");

    /* Never passing publishes nothing */
    count = 0;
    frame_at(t + 5200, "3", 59, 700, 100, true);
    frame_at(t + 5300, "3", 50, 700, 100, true);
    timer_at(t + 7000);
    for (int i = 0; i < count; i++) CHECK(strcmp(messages[i].id, "3") != 0);

    /* The UI ignores published labels. A high score from an ignored subtype neither admits
     * the track nor raises its peak, before or after a passing frame. */
    configure("{\"confidence\":60,\"ignoreClass\":[\"Car\",\"Human\"]}");
    classified_frame_at(t + 10000, "7", 98, 100, 400, true, "vehicle", "car");
    classified_frame_at(t + 10200, "7", 45, 200, 400, true, "vehicle", "truck");
    CHECK(count == 0);
    classified_frame_at(t + 10400, "7", 65, 300, 400, true, "vehicle", "truck");
    CHECK(count == 1 && strcmp(messages[0].label, "Truck") == 0 && messages[0].max_confidence == 65);
    classified_frame_at(t + 10600, "7", 99, 400, 400, true, "vehicle", "car");
    CHECK(count == 2 && !messages[1].active && !messages[1].timer);
    CHECK(strcmp(messages[1].label, "Truck") == 0 && messages[1].cx == 325);
    /* VOD retains vehicle_type on the id across raw class changes. */
    classified_frame_at(t + 10800, "7", 62, 500, 400, true, "animal", "car");
    CHECK(count == 3 && messages[2].active && strcmp(messages[2].label, "Animal") == 0);
    CHECK(messages[2].birth == t + 10800 && messages[2].max_confidence == 65);
    classified_frame_at(t + 11000, "7", 95, 600, 400, true, "human", "truck");
    CHECK(count == 4 && !messages[3].active);
    /* A stationary return below the admission threshold starts a visible segment immediately. */
    classified_frame_at(t + 11200, "7", 51, 600, 400, true, "animal", NULL);
    CHECK(count == 5 && messages[4].active && messages[4].max_confidence == 65);
    CHECK(messages[4].birth == t + 11200 && messages[4].class_confidence == 51);

    /* Hiding sends one exit. More ignored frames, repeats, and eventual removal send none. */
    for (int end_mode = 0; end_mode < 3; end_mode++) {
        configure("{\"confidence\":60,\"ignoreClass\":[\"Human\"]}");
        double s = t + 12000;
        classified_frame_at(s, "7", 75, 100, 400, true, "animal", NULL);
        frame_at(s + 200, "7", 99, 200, 400, true);
        CHECK(count == 2 && !messages[1].active && messages[1].cx == 125);
        frame_at(s + 250, "7", 99, 300, 400, true);
        frame_at(s + 300, "8", 98, 200, 400, true);
        timer_at(s + 2000);
        CHECK(count == 2 && messages[0].active);
        if (end_mode == 0) {
            end_at(s + 2100, "7");
            end_at(s + 2100, "8");
        } else if (end_mode == 1) {
            timer_at(s + 6000);
        } else {
            ObjectDetection_Reset();
        }
        CHECK(count == 2 && !messages[1].active && messages[1].timer == 0);
        CHECK(strcmp(messages[1].id, "7") == 0 && strcmp(messages[1].label, "Animal") == 0);
        CHECK(messages[1].confidence == 75 && messages[1].max_confidence == 75);
    }

    /* A wake from maxIdle starts a new birth that keeps the pass */
    configure("{\"confidence\":60,\"maxIdle\":1}");
    const double w = t + 20000;
    frame_at(w, "5", 70, 400, 400, true);
    CHECK(count == 1 && messages[0].max_confidence == 70);
    frame_at(w + 200, "5", 45, 400, 400, true);
    frame_at(w + 1400, "5", 45, 400, 400, true);   /* idle 1.2 s > maxIdle */
    CHECK(count == 2 && !messages[1].active);
    CHECK(messages[1].timer == 0);                 /* an exit, not a repeat: it ends the path */
    frame_at(w + 1450, "5", 45, 600, 400, true);   /* wakes before the next timer */
    CHECK(count == 3 && messages[2].active);
    CHECK(messages[2].birth == w + 1450);
    CHECK(messages[2].confidence == 45 && messages[2].max_confidence == 70);
    CHECK(messages[2].class_confidence == 45); /* class score starts over in this segment */

    /* A cut-off rebirth keeps the pass */
    configure("{\"confidence\":60,\"cutoff\":{\"active\":true,\"x1\":50,\"y1\":50,\"x2\":950,\"y2\":950}}");
    const double c = t + 40000;
    frame_at(c, "4", 70, 400, 400, true);
    CHECK(count == 1 && messages[0].max_confidence == 70);
    frame_at(c + 100, "4", 40, 940, 400, true);    /* center 965: leaves the cut-off area */
    CHECK(count == 3);
    /* The old identity ends before the same id is born again */
    CHECK(!messages[1].active && messages[1].birth == c);
    CHECK(messages[2].active && messages[2].birth == c + 100);
    CHECK(messages[2].confidence == 40 && messages[2].max_confidence == 70);
    CHECK(messages[2].class_confidence == 40);

    /* A scene change ends every object once, and starts every object over */
    count = 0;
    cJSON *scene = cJSON_Parse("{\"confidence\":60}");
    ObjectDetection_Config(1, scene, NULL);
    cJSON_Delete(scene);
    CHECK(count == 1 && !messages[0].active && strcmp(messages[0].id, "4") == 0);
    count = 0;
    frame_at(c + 1000, "4", 40, 400, 400, true);
    timer_at(c + 3000);
    CHECK(count == 0);

    /* The current class has its own passing score even if it changes before movement.
     * A stationary peak reaches the exit although the last observation scored lower. */
    configure("{\"confidence\":40}");
    const double s = t + 60000;
    classified_frame_at(s,       "7", 95, 100, 400, true, "vehicle", "car");
    classified_frame_at(s + 100, "7", 55, 100, 400, true, "vehicle", "truck");
    classified_frame_at(s + 200, "7", 48, 200, 400, true, "vehicle", "truck");
    CHECK(count == 2 && strcmp(messages[1].label, "Truck") == 0);
    CHECK(messages[1].class_confidence == 55 && messages[1].max_confidence == 95);
    classified_frame_at(s + 300, "7", 93, 200, 400, true, "vehicle", "truck");
    classified_frame_at(s + 400, "7", 47, 200, 400, true, "vehicle", "truck");
    CHECK(count == 2);
    ObjectDetection_Reset();
    CHECK(count == 3 && !messages[2].active && messages[2].confidence == 47);
    CHECK(messages[2].class_confidence == 93 && messages[2].max_confidence == 95);

    /* Both new labels score below the admission threshold; their segments still
     * need the actual class score to choose the more confident one. */
    configure("{\"confidence\":80}");
    classified_frame_at(s + 1000, "8", 95, 100, 400, true, "vehicle", "car");
    classified_frame_at(s + 1100, "8", 45, 200, 400, true, "vehicle", "truck");
    classified_frame_at(s + 1200, "8", 63, 300, 400, true, "vehicle", "bus");
    CHECK(count == 3 && messages[1].class_confidence == 45 && messages[2].class_confidence == 63);
    CHECK(messages[1].max_confidence == 95 && messages[2].max_confidence == 95);

    /* A filtered first move leaves the birth point after one second. The first
     * movement delivered to ProcessPaths is nine seconds later. */
    configure("{\"confidence\":60}");
    completed_paths = cJSON_CreateArray();
    trackerCallback = capture_paths;
    const double d = t + 80000;
    frame_at(d,         "9", 30, 100, 400, true);
    frame_at(d + 1000,  "9", 40, 350, 400, true);
    frame_at(d + 2000,  "9", 70, 350, 400, true);
    timer_at(d + 3000);
    frame_at(d + 5000,  "9", 70, 350, 400, true);
    frame_at(d + 8000,  "9", 70, 350, 400, true);
    frame_at(d + 10000, "9", 70, 500, 400, true);
    frame_at(d + 10100, "9", 70, 600, 400, true);
    end_at(d + 10200, "9");
    CHECK(cJSON_GetArraySize(completed_paths) == 1);
    cJSON *path = cJSON_GetArrayItem(completed_paths, 0);
    cJSON *points = cJSON_GetObjectItem(path, "path");
    CHECK(cJSON_GetArraySize(points) == 3);
    CHECK(cJSON_GetObjectItem(cJSON_GetArrayItem(points, 0), "d")->valuedouble == 1);
    CHECK(cJSON_GetObjectItem(path, "dwell")->valuedouble == 1);

    /* Two publishable paths on one id. A listed repeat crosses maxIdle, then a
     * movement starts the second path before the next timer can run. */
    configure("{\"confidence\":60,\"maxIdle\":1}");
    const double r = t + 100000;
    frame_at(r,        "10", 70, 100, 400, true);
    frame_at(r + 1100, "10", 70, 200, 400, true);
    frame_at(r + 1200, "10", 70, 100, 400, true);
    frame_at(r + 2250, "10", 0, 100, 400, false);
    CHECK(cJSON_GetArraySize(completed_paths) == 2);
    CHECK(messages[3].max_speed > 0 && messages[3].directions == 1);
    frame_at(r + 2300, "10", 70, 400, 400, true);
    CHECK(messages[4].speed == 0 && messages[4].max_speed == 0 && messages[4].directions == 0);
    frame_at(r + 2600, "10", 70, 300, 400, true);
    CHECK(messages[5].directions == 0); /* the first move establishes the new heading */
    frame_at(r + 2700, "10", 70, 200, 400, true);
    frame_at(r + 3800, "10", 0, 200, 400, false);
    CHECK(cJSON_GetArraySize(completed_paths) == 3 && count == 8);
    timer_at(r + 4800);
    end_at(r + 4900, "10");
    CHECK(count == 8);  /* sleeping tracker already ended */
    for (int i = 1; i <= 2; ++i) {
        path = cJSON_GetArrayItem(completed_paths, i);
        points = cJSON_GetObjectItem(path, "path");
        CHECK(cJSON_GetArraySize(points) == 3);
        CHECK(cJSON_GetObjectItem(path, "timestamp")->valuedouble == (i == 1 ? r : r + 2300));
        CHECK(cJSON_GetObjectItem(cJSON_GetArrayItem(points, 0), "d")->valuedouble == (i == 1 ? 1.1 : 0.3));
    }
    CHECK(cJSON_GetObjectItem(path, "maxSpeed")->valuedouble == 0);

    /* Two moves at 30 fps produce a publishable three-point path even though the
     * first movement's displayed age rounds to zero. */
    configure("{\"confidence\":60,\"ignoreClass\":[\"Animal\"]}");
    const double fast = r + 10000;
    frame_at(fast,      "11", 70, 100, 400, true);
    frame_at(fast + 33, "11", 70, 200, 400, true);
    frame_at(fast + 66, "11", 70, 300, 400, true);
    classified_frame_at(fast + 100, "11", 99, 500, 400, true, "animal", NULL);
    CHECK(cJSON_GetArraySize(completed_paths) == 4);
    points = cJSON_GetObjectItem(cJSON_GetArrayItem(completed_paths, 3), "path");
    CHECK(cJSON_GetArraySize(points) == 3);
    CHECK(cJSON_GetObjectItem(cJSON_GetArrayItem(points, 1), "x")->valueint == 225);
    CHECK(cJSON_GetObjectItem(cJSON_GetArrayItem(points, 1), "d")->valuedouble == 0.033);
    CHECK(!cJSON_GetObjectItem(PathCache, "11"));

    /* The same id's next path begins where it becomes visible again. */
    for (int i = 1; i <= 30; i++) {
        classified_frame_at(fast + i * 1000, "11", 99, 500, 400, true, "animal", NULL);
        timer_at(fast + i * 1000);
    }
    CHECK(count == 4 && !messages[3].active);
    frame_at(fast + 30100, "11", 50, 500, 400, true);
    frame_at(fast + 30200, "11", 50, 600, 400, true);
    frame_at(fast + 30300, "11", 50, 700, 400, true);
    end_at(fast + 30400, "11");
    CHECK(cJSON_GetArraySize(completed_paths) == 5);
    path = cJSON_GetArrayItem(completed_paths, 4);
    CHECK(cJSON_GetObjectItem(path, "timestamp")->valuedouble == fast + 30100);
    CHECK(cJSON_GetObjectItem(path, "bx")->valueint == 525);
    CHECK(cJSON_GetObjectItem(path, "confidence")->valueint == 70);
    CHECK(cJSON_GetObjectItem(path, "lens")->valueint == 0);   /* lens 1, from the tracker message */
    cJSON_Delete(completed_paths);
    cJSON_Delete(PathCache);

    puts("PASS: tracker messages carry the confidence the object passed with, through repeats, wakes and rebirths.");
    return 0;
}
''', sources=("cJSON.c",))
