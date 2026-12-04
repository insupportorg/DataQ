"""Regression: python tests/test_vod_drop.py (see native_harness.py for compiler setup)."""
import re
from native_harness import APP, function, run

source = (APP / "VOD.c").read_text(encoding="utf-8-sig")
# Exercise the production cache and callback; stub only the SDK/transport interfaces.
types = source[source.index("typedef struct {"):source.index("static vod_internal_ctx_t g_ctx")]
limits = "\n".join(re.search(rf"^static [^;\n]*\b{name}\b[^;\n]*;", source, re.M).group(0) for name in (
    "MAX_MISSING_FRAMES",
))
functions = "\n".join(function(source, signature) for signature in (
    "static void format_out_id(",
    "static void free_tracked_object(",
    "static void clear_object_map(",
    "static object_map_entry_t *find_entry(",
    "static int out_id_taken(",
    "static uint32_t allocate_out_id(",
    "static tracked_object_t *create_tracked(",
    "static void remove_inactive_objects_from_cache(",
    "static void transform_bbox(",
    "static void detection_callback(",
))
run(r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "VOD.h"
#include "video_object_detection.pb-c.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)
#define LOG_WARN(...) ((void)0)
#define LOG_TRACE(...) ((void)0)
#ifdef _MSC_VER
#define strdup _strdup
#endif
typedef struct sdk_class video_object_detection_subscriber_class_t;
typedef struct sdk_subscriber video_object_detection_subscriber_t;
static int vod_mutex;
static bool vod_stopping;
static int vod_predictions;
static void g_mutex_lock(int* mutex) {}
static void g_mutex_unlock(int* mutex) {}
static double g_get_monotonic_time(void) { return 100000000; }
static const char* get_class_name(int id) { return "Human"; }
static const char* get_attr_type_name(uint32_t id) { return "Color"; }
static const char* get_attr_class_name(uint32_t type, uint32_t id) { return "Blue"; }
static VOD__Scene input_scene;
VOD__Scene* vod__scene__unpack(ProtobufCAllocator* allocator, size_t size, const uint8_t* data) {
    return &input_scene;
}
void vod__scene__free_unpacked(VOD__Scene* scene, ProtobufCAllocator* allocator) {}
''' + limits + "\n" + types + r'''
static vod_internal_ctx_t g_ctx = {0};
static vod_channel_t g_ch[VOD_MAX_LENSES];
static int g_lens_count;
''' + functions + r'''
static vod_object_t observed[4];
static size_t observed_count;
static int observed_lens;
static void receive(int lens, const vod_object_t* objects, size_t count, void* data) {
    CHECK(count <= 4);
    observed_count = count;
    observed_lens = lens;
    if (count) memcpy(observed, objects, count * sizeof(*objects));
}
static void frame_on(int lens, VOD__Detection** detections, size_t count, VOD__Event** events, size_t event_count) {
    input_scene.n_detections = count;
    input_scene.detections = detections;
    input_scene.n_events = event_count;
    input_scene.events = events;
    observed_count = 0;
    observed_lens = 0;
    detection_callback(NULL, 0, &g_ch[lens - 1]);
}
static void frame(VOD__Detection** detections, size_t count, VOD__Event** events, size_t event_count) {
    frame_on(1, detections, count, events, event_count);
}
// updated: an accepted detection refreshed the object in this scene
static void expect(const char* id, bool active, bool updated) {
    int matches = 0;
    for (size_t i = 0; i < observed_count; ++i) {
        if (strcmp(observed[i].id, id) == 0) {
            matches++;
            CHECK(observed[i].active == active);
            CHECK(observed[i].updated == updated);
            CHECK(observed[i].confidence == 90);
            CHECK(strcmp(observed[i].class_name, "Human") == 0);
        }
    }
    CHECK(matches == 1);
}
static void empty_frames(int count) {
    for (int i = 0; i < count; ++i) frame(NULL, 0, NULL, 0);
}
static void reset_lenses(int lenses) {
    for (int i = 0; i < VOD_MAX_LENSES; ++i) clear_object_map(&g_ch[i]);
    memset(g_ch, 0, sizeof(g_ch));
    for (int i = 0; i < lenses; ++i) g_ch[i].lens = i + 1;
    g_lens_count = lenses;
    memset(&g_ctx, 0, sizeof(g_ctx));
    g_ctx.cb = receive;
    g_ctx.num_classes = 1;
    vod_predictions = 0;
}
static void reset(void) {
    reset_lenses(1);
}
int main(void) {
    VOD__Detection first = {0}, second = {0};
    first.id = 1;
    first.score = 90;
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_CONFIDENT;
    first.left = -0.5f; first.top = 0.5f; first.right = 0.5f; first.bottom = -0.5f;
    second = first;
    second.id = 2;
    VOD__Detection* detections[] = {&first, &second};

    // No delete event: retain the four-frame grace period as repeats, then emit one terminal object.
    reset();
    frame(detections, 1, NULL, 0);
    expect("1", true, true);
    for (int i = 1; i <= 4; ++i) {
        empty_frames(1);
        CHECK(observed_count == 1);
        expect("1", true, false);
    }
    empty_frames(1);
    CHECK(observed_count == 1);
    expect("1", false, false);
    CHECK(g_ch[0].object_map == NULL);
    empty_frames(100);
    CHECK(observed_count == 0);

    // A new accepted observation restarts the grace period.
    reset();
    frame(detections, 1, NULL, 0);
    empty_frames(4);
    frame(detections, 1, NULL, 0);
    expect("1", true, true);
    empty_frames(4);
    expect("1", true, false);
    empty_frames(1);
    expect("1", false, false);

    // A stationary object is still alive and updated when fresh detections keep arriving.
    reset();
    for (int i = 0; i < 100; ++i) {
        frame(detections, 1, NULL, 0);
        expect("1", true, true);
    }

    // Explicit deletes remain immediate.
    VOD__Event deletion = {0};
    deletion.action = VOD__EVENT_ACTION__EVENT_DELETE;
    deletion.object_id = 1;
    VOD__Event* events[] = {&deletion};
    frame(NULL, 0, events, 1);
    expect("1", false, false);
    CHECK(g_ch[0].object_map == NULL);

    // A delete for an id no longer cached (e.g. already expired) creates nothing.
    frame(NULL, 0, events, 1);
    CHECK(observed_count == 0 && g_ch[0].object_map == NULL);

    // A connect ends the merged sources at once; the target continues.
    reset();
    frame(detections, 2, NULL, 0);
    int32_t sources[] = {1, 2};
    VOD__Event connection = {0};
    connection.action = VOD__EVENT_ACTION__EVENT_CONNECT;
    connection.object_id = 2;
    connection.n_object_ids = 2;
    connection.object_ids = sources;
    VOD__Event* connections[] = {&connection};
    frame(detections + 1, 1, connections, 1);
    expect("1", false, false);
    expect("2", true, true);
    frame(detections + 1, 1, NULL, 0);
    CHECK(observed_count == 1);
    expect("2", true, true);

    // A source or deleted id that is still listed in the event's scene stays ended.
    reset();
    frame(detections, 2, NULL, 0);
    frame(detections, 2, connections, 1);
    expect("1", false, false);
    expect("2", true, true);
    frame(detections + 1, 1, NULL, 0);
    CHECK(observed_count == 1);
    deletion.object_id = 2;
    frame(detections + 1, 1, events, 1);
    expect("2", false, false);
    CHECK(g_ch[0].object_map == NULL);
    deletion.object_id = 1;

    // A connect into an uncached target continues the source as the target,
    // still output under the source id, until the target is deleted.
    reset();
    frame(detections + 1, 1, NULL, 0);
    int32_t source[] = {2};
    VOD__Event merge = {0};
    merge.action = VOD__EVENT_ACTION__EVENT_CONNECT;
    merge.object_id = 1;
    merge.n_object_ids = 1;
    merge.object_ids = source;
    VOD__Event* merges[] = {&merge};
    frame(detections, 1, merges, 1);
    CHECK(observed_count == 1);
    expect("2", true, true);
    for (int i = 0; i < 10; ++i) frame(detections, 1, NULL, 0);
    CHECK(observed_count == 1);
    expect("2", true, true);
    frame(NULL, 0, events, 1);
    CHECK(observed_count == 1);
    expect("2", false, false);
    CHECK(g_ch[0].object_map == NULL);

    // One object's detections must not keep another missing object alive.
    reset();
    frame(detections, 2, NULL, 0);
    for (int i = 0; i < 5; ++i) frame(detections, 1, NULL, 0);
    expect("1", true, true);
    expect("2", false, false);
    frame(detections, 1, NULL, 0);
    CHECK(observed_count == 1);
    expect("1", true, true);

    // Rejected predictions and zero-score detections keep a listed track alive as
    // unchanged repeats; it expires once VOD stops listing it.
    reset();
    frame(detections, 1, NULL, 0);
    int x = observed[0].x;
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_UNCONFIDENT;
    first.left = 0.0f;
    for (int i = 0; i < 10; ++i) frame(detections, 1, NULL, 0);
    expect("1", true, false);
    CHECK(observed[0].x == x);
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_CONFIDENT;
    first.score = 0;
    for (int i = 0; i < 10; ++i) frame(detections, 1, NULL, 0);
    expect("1", true, false);
    CHECK(observed[0].x == x);
    first.score = 90;
    first.left = -0.5f;
    empty_frames(4);
    expect("1", true, false);
    empty_frames(1);
    expect("1", false, false);
    CHECK(g_ch[0].object_map == NULL);

    // A rejected detection does not create a track.
    reset();
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_UNCONFIDENT;
    frame(detections, 1, NULL, 0);
    CHECK(observed_count == 0 && g_ch[0].object_map == NULL);
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_CONFIDENT;

    // Untracked detections carry no track id: they neither keep a track alive
    // nor create one, even with predictions enabled.
    reset();
    frame(detections, 1, NULL, 0);
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__UNTRACKED;
    for (int i = 1; i <= 4; ++i) {
        frame(detections, 1, NULL, 0);
        expect("1", true, false);
    }
    frame(detections, 1, NULL, 0);
    expect("1", false, false);
    reset();
    vod_predictions = 1;
    frame(detections, 1, NULL, 0);
    CHECK(observed_count == 0 && g_ch[0].object_map == NULL);
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_CONFIDENT;

    // Predictions remain eligible when that option is enabled.
    reset();
    vod_predictions = 1;
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_UNCONFIDENT;
    for (int i = 0; i < 10; ++i) frame(detections, 1, NULL, 0);
    expect("1", true, true);
    first.detection_status = VOD__DETECTION__DETECTION_STATUS__TRACKED_CONFIDENT;

    // The source id is still listed in the connect scene: one continued object, not two.
    reset();
    vod_predictions = 0;
    frame(detections + 1, 1, NULL, 0);
    frame(detections, 2, merges, 1);
    CHECK(observed_count == 1);
    expect("2", true, true);

    // A later detection that reuses the retired VOD id is a different consumer id.
    frame(detections, 2, NULL, 0);
    CHECK(observed_count == 2);
    expect("2", true, true);
    int others = 0;
    for (size_t i = 0; i < observed_count; ++i) {
        if (strcmp(observed[i].id, "2") == 0) continue;
        others++;
        CHECK(observed[i].active && observed[i].updated);
        CHECK(strcmp(observed[i].id, "1") != 0);
    }
    CHECK(others == 1);

    // Several lenses: each keeps its own tracks. The same VOD id on two lenses gives two
    // consumer ids (track * 10 + the lens as payloads number it, lens - 1), and one lens's
    // scenes never age or end the other's.
    reset_lenses(2);
    first.id = 57;
    frame_on(1, detections, 1, NULL, 0);
    CHECK(observed_lens == 1);
    expect("570", true, true);
    frame_on(2, detections, 1, NULL, 0);
    CHECK(observed_lens == 2);
    expect("571", true, true);
    for (int i = 0; i < 10; ++i) frame_on(2, NULL, 0, NULL, 0);
    CHECK(observed_lens == 2 && observed_count == 0);
    CHECK(g_ch[1].object_map == NULL && g_ch[0].object_map != NULL);
    frame_on(1, detections, 1, NULL, 0);
    expect("570", true, true);
    frame_on(2, detections, 1, NULL, 0);
    deletion.object_id = 57;
    frame_on(2, NULL, 0, events, 1);
    expect("571", false, false);
    frame_on(1, detections, 1, NULL, 0);
    expect("570", true, true);
    deletion.object_id = 1;

    // A single lens keeps the raw VOD id.
    reset();
    frame(detections, 1, NULL, 0);
    CHECK(observed_lens == 1);
    expect("57", true, true);
    first.id = 1;

    vod_stopping = true;
    frame(detections, 1, NULL, 0);
    CHECK(observed_lens == 0 && observed_count == 0);
    reset_lenses(0);
    puts("PASS: missing-frame expiry, recovery, stationary detections, deletes, connects, same-scene ends, "
         "connects into uncached targets, per-object expiry, rejected repeats, untracked and prediction filtering, "
         "connect overlap, retired-id reuse, per-lens tracks and lens-encoded ids.");
    return 0;
}
''')
