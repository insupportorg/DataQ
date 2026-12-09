"""Tracker and path data for the web UI's HTTP polling fallback. python tests/test_overlay_snapshots.py"""
from native_harness import APP, LENS_PAYLOAD, function, run

source = (APP / "main.c").read_text(encoding="utf-8-sig")


def between(start, end):
    first = source.index(start)
    return source[first:source.index(end, first)]


trackers = between("#define TRACKERS_SNAPSHOT_IDLE_US", "void Tracker_Data(")
paths = between("#define RECENT_PATHS_MAX", "void Publish_Path(")

# Wiring: Tracker_Data hands every message to the snapshot instead of freeing it,
# Publish_Path keeps every published path, and the endpoint serves both
tracker_data = function(source, "void Tracker_Data(")
if "Trackers_Snapshot_Keep(tracker);" not in tracker_data or "cJSON_Delete(tracker)" in tracker_data:
    raise SystemExit("Tracker_Data must end by handing tracker to Trackers_Snapshot_Keep")
publish_path = function(source, "void Publish_Path(")
if publish_path.find("Recent_Paths_Add(path);") < publish_path.find("MQTT_Publish_JSON("):
    raise SystemExit("Publish_Path must keep the path it publishes")
endpoint = function(source, "static void HTTP_ObjectDetections(")
for call in ("Trackers_Snapshot_Print(lens)", "Recent_Paths_Print(lens, since, boot)"):
    if call not in endpoint:
        raise SystemExit("HTTP_ObjectDetections must serve " + call)

run(r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)

/* Minimal GLib: a lock that must pair up, and a clock the test moves */
typedef long long gint64;
typedef int gboolean;
#define G_USEC_PER_SEC 1000000LL
#define G_GINT64_FORMAT "lld"
#define G_LOCK_DEFINE_STATIC(name) static int name##_locked = 0
#define G_LOCK(name) do { CHECK(!name##_locked); name##_locked = 1; } while (0)
#define G_UNLOCK(name) do { CHECK(name##_locked); name##_locked = 0; } while (0)
static gint64 clock_us = 1000 * G_USEC_PER_SEC;
static gint64 g_get_monotonic_time(void) { return clock_us; }
static gint64 wall_us = 1700000000LL * G_USEC_PER_SEC;
static gint64 g_get_real_time(void) { return wall_us; }
#define LENS_MAX 8
''' + LENS_PAYLOAD + trackers + paths + r'''

static int allocations = 0;
static void* counting_malloc(size_t size) { allocations++; return malloc(size); }
static void counting_free(void *p) { if (p) allocations--; free(p); }

/* lens 0: a message without "lens". Payloads number lenses from 0: lens N is "lens": N-1 */
static void keep_lens(const char *id, int active, int x, int lens) {
    cJSON *t = cJSON_CreateObject();
    if (id) cJSON_AddStringToObject(t, "id", id);
    cJSON_AddBoolToObject(t, "active", active);
    cJSON_AddNumberToObject(t, "x", x);
    if (lens) cJSON_AddNumberToObject(t, "lens", lens - 1);
    Trackers_Snapshot_Keep(t);
}
static void keep(const char *id, int active, int x) { keep_lens(id, active, x, 0); }

/* The polled list as "id:x id:x ..." */
static char listed[4096];
static const char* poll_trackers_lens(int lens) {
    char *json = Trackers_Snapshot_Print(lens);
    CHECK(json);
    cJSON *body = cJSON_Parse(json);
    cJSON_free(json);
    CHECK(body);
    cJSON *item;
    listed[0] = 0;
    cJSON_ArrayForEach(item, cJSON_GetObjectItem(body, "list")) {
        char entry[64];
        snprintf(entry, sizeof(entry), "%s%s:%d", listed[0] ? " " : "",
                 cJSON_GetObjectItem(item, "id")->valuestring,
                 cJSON_GetObjectItem(item, "x")->valueint);
        strcat(listed, entry);
    }
    cJSON_Delete(body);
    return listed;
}
static const char* poll_trackers(void) { return poll_trackers_lens(1); }

/* lens 0: a path without "lens"; lens N has "lens": N-1 */
static void publish_lens(int n, int lens) {
    cJSON *p = cJSON_CreateObject();
    cJSON_AddNumberToObject(p, "n", n);
    if (lens) cJSON_AddNumberToObject(p, "lens", lens - 1);
    Recent_Paths_Add(p);
    cJSON_Delete(p);
}
static void publish(int n) { publish_lens(n, 0); }
static void clear_paths(void) {
    for (int lens = 0; lens <= LENS_MAX; lens++) {
        for (int i = 0; i < RECENT_PATHS_MAX; i++) {
            cJSON_free(recent_paths[lens][i]);
            recent_paths[lens][i] = NULL;
        }
        recent_paths_seq[lens] = 0;
    }
}

/* The poll response as "seq all|delta n n ..."; boot is the one it was sent */
static char paths_seen[512];
static gint64 boot = 0;
static const char* poll_paths_lens(int lens, gint64 since) {
    char *json = Recent_Paths_Print(lens, since, boot);
    CHECK(json);
    cJSON *body = cJSON_Parse(json);
    free(json);
    CHECK(body);
    boot = (gint64)cJSON_GetObjectItem(body, "boot")->valuedouble;
    cJSON *item;
    snprintf(paths_seen, sizeof(paths_seen), "%d %s", cJSON_GetObjectItem(body, "seq")->valueint,
             cJSON_IsTrue(cJSON_GetObjectItem(body, "all")) ? "all" : "delta");
    cJSON_ArrayForEach(item, cJSON_GetObjectItem(body, "list")) {
        char entry[16];
        snprintf(entry, sizeof(entry), " %d", cJSON_GetObjectItem(item, "n")->valueint);
        strcat(paths_seen, entry);
    }
    cJSON_Delete(body);
    return paths_seen;
}
static const char* poll_paths(gint64 since) { return poll_paths_lens(1, since); }

int main(void) {
    cJSON_Hooks hooks = { counting_malloc, counting_free };
    cJSON_InitHooks(&hooks);

    /* Nobody has polled: messages are freed, not kept */
    keep("a", 1, 1);
    CHECK(allocations == 0 && trackers_snapshot_count == 0);
    CHECK(strcmp(poll_trackers(), "") == 0);

    /* Polled: the latest message per id, in the order the ids arrived */
    keep("a", 1, 1);
    keep("b", 1, 2);
    keep("a", 1, 3);
    CHECK(strcmp(poll_trackers(), "a:3 b:2") == 0);
    keep("c", 0, 4);              /* an exit for an id never kept */
    keep(NULL, 1, 5);             /* no id */
    keep("a", 0, 6);              /* a leaves */
    CHECK(strcmp(poll_trackers(), "b:2") == 0);

    /* Each lens polls its own objects; a message without "lens" is lens 1 */
    keep_lens("c2", 1, 9, 2);
    keep_lens("d1", 1, 10, 1);
    CHECK(strcmp(poll_trackers(), "b:2 d1:10") == 0);
    CHECK(strcmp(poll_trackers_lens(2), "c2:9") == 0);
    CHECK(strcmp(poll_trackers_lens(3), "") == 0);
    keep_lens("c2", 0, 9, 2);
    keep_lens("d1", 0, 10, 1);
    CHECK(strcmp(poll_trackers_lens(2), "") == 0);
    CHECK(strcmp(poll_trackers(), "b:2") == 0);

    /* The set grows past its first allocation */
    for (int i = 0; i < 40; i++) {
        char id[8];
        snprintf(id, sizeof(id), "n%d", i);
        keep(id, 1, i);
    }
    CHECK(trackers_snapshot_count == 41);
    poll_trackers();
    CHECK(strncmp(listed, "b:2 n0:0 n1:1 ", 14) == 0 && strstr(listed, " n39:39") != NULL);

    /* An id silent past the stale limit is dropped; one that kept talking stays */
    clock_us += 3 * G_USEC_PER_SEC;
    keep("b", 1, 7);
    clock_us += 3 * G_USEC_PER_SEC;
    CHECK(strcmp(poll_trackers(), "b:7") == 0);
    CHECK(trackers_snapshot_count == 1);

    /* Polls stop: the next message clears the set and frees it all */
    clock_us += 6 * G_USEC_PER_SEC;
    keep("b", 1, 8);
    CHECK(trackers_snapshot_count == 0 && trackers_snapshot == NULL);
    CHECK(allocations == 0);

    /* Paths: nothing published yet. The first poll has no boot, so gets all */
    CHECK(strcmp(poll_paths(0), "0 all") == 0);
    CHECK(boot == wall_us);
    CHECK(strcmp(poll_paths(-1), "0 all") == 0);
    CHECK(strcmp(poll_paths(0), "0 delta") == 0);

    publish(1); publish(2); publish(3);
    CHECK(strcmp(poll_paths(-1), "3 all 1 2 3") == 0);
    CHECK(strcmp(poll_paths(0), "3 delta 1 2 3") == 0);
    CHECK(strcmp(poll_paths(1), "3 delta 2 3") == 0);
    CHECK(strcmp(poll_paths(3), "3 delta") == 0);
    CHECK(strcmp(poll_paths(7), "3 all 1 2 3") == 0);   /* a seq this run never gave out */

    /* Only the last RECENT_PATHS_MAX are kept */
    for (int n = 4; n <= 15; n++) publish(n);
    CHECK(strcmp(poll_paths(-1), "15 all 6 7 8 9 10 11 12 13 14 15") == 0);
    CHECK(strcmp(poll_paths(5), "15 delta 6 7 8 9 10 11 12 13 14 15") == 0);
    CHECK(strcmp(poll_paths(4), "15 all 6 7 8 9 10 11 12 13 14 15") == 0);   /* 5 is gone */
    CHECK(strcmp(poll_paths(12), "15 delta 13 14 15") == 0);
    CHECK(strcmp(poll_paths(15), "15 delta") == 0);

    /* Each lens keeps its own paths and seqs; a path without "lens" is lens 1 */
    publish_lens(201, 2);
    publish_lens(202, 2);
    CHECK(strcmp(poll_paths(15), "15 delta") == 0);
    CHECK(strcmp(poll_paths_lens(2, -1), "2 all 201 202") == 0);
    CHECK(strcmp(poll_paths_lens(2, 1), "2 delta 202") == 0);
    publish_lens(16, 1);
    CHECK(strcmp(poll_paths(15), "16 delta 16") == 0);
    CHECK(strcmp(poll_paths_lens(2, 2), "2 delta") == 0);
    publish_lens(900, 9);                                    /* not a lens: not kept */
    CHECK(Recent_Paths_Print(9, -1, boot) == NULL);

    /* The app restarts and publishes past the seq the page had: a poll with
     * the old boot gets every kept path, not the ones after its seq */
    clear_paths();
    CHECK(allocations == 0);
    recent_paths_boot = 0;
    wall_us += 60 * G_USEC_PER_SEC;
    gint64 old_boot = boot;
    for (int n = 101; n <= 107; n++) publish(n);
    CHECK(strcmp(poll_paths(5), "7 all 101 102 103 104 105 106 107") == 0);
    CHECK(boot != old_boot && boot == wall_us);
    CHECK(strcmp(poll_paths(5), "7 delta 106 107") == 0);   /* the new boot carries on */
    boot = 0;                                                /* a poll without boot */
    CHECK(strcmp(poll_paths(7), "7 all 101 102 103 104 105 106 107") == 0);

    clear_paths();
    CHECK(allocations == 0);

    puts("PASS: trackers keep each id's latest message while polled; paths poll by seq and boot; each lens polls its own.");
    return 0;
}
''', sources=("cJSON.c",))
