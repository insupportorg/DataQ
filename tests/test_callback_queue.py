"""ObjectDetection callbacks reach main.c in order, on the main loop. python tests/test_callback_queue.py"""
import re
from native_harness import APP, function, run

source = (APP / "ObjectDetection.c").read_text(encoding="utf-8-sig")

# Wiring: only the dispatcher calls into main.c, and every producer queues under the mutex
dispatcher = function(source, "static gboolean od_dispatch_callbacks(")
for name in ("detectionsCallback(", "trackerCallback("):
    if source.count(name) != dispatcher.count(name):
        raise SystemExit("%s must only be called from od_dispatch_callbacks" % name)


def queues_then_flushes(signature, queue_call):
    body = function(source, signature)
    unlock = body.rfind("g_mutex_unlock(&detection_mutex);")
    if not (0 <= body.rfind(queue_call) < unlock < body.rfind("od_flush_callbacks();")):
        raise SystemExit("%s must call %s before its last unlock and od_flush_callbacks() after it"
                         % (signature, queue_call))


queues_then_flushes("static void VOD_Data(", "od_queue_callbacks(")
queues_then_flushes("gboolean update_trackers(", "od_queue_callbacks(")
queues_then_flushes("void ObjectDetection_Reset(", "od_reset_locked(")
# The scene reset shares the config swap's critical section
queues_then_flushes("void ObjectDetection_Config(", "od_reset_locked(")
if "od_queue_callbacks(" not in function(source, "static void od_reset_locked("):
    raise SystemExit("od_reset_locked must queue its callbacks")

start = source.index("} tracker_callback_data_t;") + len("} tracker_callback_data_t;")
queue = source[start:source.index("/* Call without detection_mutex held */", start)]
queue += function(source, "static void od_flush_callbacks(")

run(r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)
#define LOG_WARN(...) fprintf(stderr, __VA_ARGS__)

/* Minimal GLib: lists, queues, a no-op mutex, and a main context that either
 * runs invoked functions at once (main thread) or holds them (other thread). */
typedef int gboolean;
typedef void* gpointer;
typedef gboolean (*GSourceFunc)(gpointer);
#define G_SOURCE_REMOVE 0
typedef struct _GList { void *data; struct _GList *next, *prev; } GList;
typedef struct { GList *head, *tail; unsigned length; } GQueue;
#define G_QUEUE_INIT { NULL, NULL, 0 }
typedef struct { int locked; } GMutex;
static void g_mutex_lock(GMutex *m) { CHECK(!m->locked); m->locked = 1; }
static void g_mutex_unlock(GMutex *m) { CHECK(m->locked); m->locked = 0; }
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
static int on_main_thread = 1;
static int held = 0;
static void g_main_context_invoke(void *context, GSourceFunc function, gpointer data) {
    (void)context;
    if (on_main_thread) function(data); else held++;
}

static GMutex detection_mutex;
typedef void (*ObjectDetection_Callback)(cJSON *detections, int lens);
typedef void (*TrackerDetection_Callback)(cJSON *detections, int timer);
static ObjectDetection_Callback detectionsCallback = 0;
static TrackerDetection_Callback trackerCallback = 0;
typedef struct {
    cJSON *payload;
    int timer;
} tracker_callback_data_t;
''' + queue + r'''

static char seen[256];
static void detections_cb(cJSON *list, int lens) {
    CHECK(!detection_mutex.locked);
    char entry[32];
    snprintf(entry, sizeof(entry), "%s%d ", cJSON_GetArrayItem(list, 0)->valuestring, lens);
    strcat(seen, entry);
    cJSON_Delete(list);
}
static void tracker_cb(cJSON *tracker, int timer) {
    CHECK(!detection_mutex.locked);
    strcat(seen, cJSON_GetObjectItem(tracker, "id")->valuestring);
    strcat(seen, timer ? "+ " : " ");
    cJSON_Delete(tracker);
}

static int allocations = 0;
static void* counting_malloc(size_t size) { allocations++; return malloc(size); }
static void counting_free(void *p) { if (p) allocations--; free(p); }

static cJSON* list_of(const char *name) {
    cJSON *list = cJSON_CreateArray();
    cJSON_AddItemToArray(list, cJSON_CreateString(name));
    return list;
}
static GList* tracker(GList *trackers, const char *id, int timer) {
    tracker_callback_data_t *cb = malloc(sizeof(*cb));
    cb->payload = cJSON_CreateObject();
    cJSON_AddStringToObject(cb->payload, "id", id);
    cb->timer = timer;
    return g_list_prepend(trackers, cb);   /* as the producers build their lists */
}
/* One producer step: queue under the mutex, flush after it */
static void produce_lens(int lens, cJSON *detections, GList *trackers) {
    g_mutex_lock(&detection_mutex);
    od_queue_callbacks(lens, detections, trackers);
    g_mutex_unlock(&detection_mutex);
    od_flush_callbacks();
}
static void produce(cJSON *detections, GList *trackers) { produce_lens(1, detections, trackers); }

int main(void) {
    cJSON_Hooks hooks = { counting_malloc, counting_free };
    cJSON_InitHooks(&hooks);
    detectionsCallback = detections_cb;
    trackerCallback = tracker_cb;

    /* Main thread: dispatched at once, detections before trackers */
    produce(list_of("A"), tracker(tracker(NULL, "a1", 0), "a2", 1));
    CHECK(strcmp(seen, "A1 a1 a2+ ") == 0);

    /* Another thread: held for the main loop, then dispatched in production order */
    seen[0] = 0;
    on_main_thread = 0;
    produce(list_of("B"), tracker(NULL, "b1", 0));
    produce(NULL, tracker(NULL, "c1", 1));      /* a reaper step: trackers only */
    produce(list_of("D"), NULL);
    produce(NULL, NULL);                        /* nothing to queue */
    CHECK(held == 4 && seen[0] == 0);
    on_main_thread = 1;
    od_dispatch_callbacks(NULL);                /* the first held dispatch drains all */
    CHECK(strcmp(seen, "B1 b1 c1+ D1 ") == 0);
    CHECK(od_dispatch_callbacks(NULL) == G_SOURCE_REMOVE);   /* later ones find nothing */
    CHECK(strcmp(seen, "B1 b1 c1+ D1 ") == 0);

    /* A main-thread producer drains earlier held work first */
    seen[0] = 0;
    on_main_thread = 0;
    produce(list_of("E"), NULL);
    on_main_thread = 1;
    produce(NULL, tracker(NULL, "f1", 1));
    CHECK(strcmp(seen, "E1 f1+ ") == 0);

    /* Each list reaches main.c with the lens it came from */
    seen[0] = 0;
    produce_lens(2, list_of("H"), NULL);
    produce_lens(3, list_of("I"), tracker(NULL, "i1", 0));
    CHECK(strcmp(seen, "H2 I3 i1 ") == 0);

    /* Without subscribers the payloads are freed, not leaked */
    detectionsCallback = 0;
    trackerCallback = 0;
    produce(list_of("G"), tracker(NULL, "g1", 0));
    CHECK(od_callback_queue.length == 0);
    CHECK(allocations == 0);

    puts("PASS: callbacks dispatch on the main loop in production order; unsubscribed payloads are freed.");
    return 0;
}
''', sources=("cJSON.c",))
