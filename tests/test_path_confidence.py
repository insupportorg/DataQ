"""A path's confidence is its highest during tracking. python tests/test_path_confidence.py"""
from native_harness import APP, LENS_PAYLOAD, function, run

main = (APP / "main.c").read_text(encoding="utf-8-sig")
paths = "\n".join(function(main, signature) for signature in (
    "static void Path_Add_Box_From(",
    "static void Path_Add_Box(",
    "static int Path_Tracker_Confidence(",
    "static void Path_Raise_Confidence(",
    "static void Path_Update_Class(",
    "cJSON* ProcessPaths(",
))
stitch = (APP / "Stitch.c").read_text(encoding="utf-8-sig")
merge = "\n".join(function(stitch, signature) for signature in (
    "static double point_distance(",
    "static int class_match(",
    "static int class_confidence(",
    "static cJSON* merge_paths(",
))

run(r'''
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)
int GeoSpace_transform(int lens, int x, int y, double *lat, double *lon) { (void)lens; (void)x; (void)y; (void)lat; (void)lon; return 0; }
double ACAP_DEVICE_Timestamp(void) { return 5000; }
cJSON* PathCache;
static int stitch_allow_class_switch = 0;
''' + LENS_PAYLOAD + paths + "\n" + merge + r'''

/* maxConfidence < 0: a message without it */
static const char *tracker_class = "Human";
static int tracker_class_confidence = -1;
static cJSON* tracker(const char *id, double timestamp, int active, int cx, int confidence, int maxConfidence) {
    cJSON* obj = cJSON_CreateObject();
    cJSON_AddStringToObject(obj, "id", id);
    cJSON_AddStringToObject(obj, "class", tracker_class);
    if (tracker_class_confidence >= 0) cJSON_AddNumberToObject(obj, "classConfidence", tracker_class_confidence);
    cJSON_AddNumberToObject(obj, "confidence", confidence);
    if (maxConfidence >= 0) cJSON_AddNumberToObject(obj, "maxConfidence", maxConfidence);
    cJSON_AddNumberToObject(obj, "age", 2);
    cJSON_AddNumberToObject(obj, "distance", 2);
    cJSON_AddNumberToObject(obj, "timestamp", timestamp);
    cJSON_AddNumberToObject(obj, "previousTimestamp", timestamp - 1000);
    cJSON_AddNumberToObject(obj, "birth", 1000);
    cJSON_AddNumberToObject(obj, "cx", cx);
    cJSON_AddNumberToObject(obj, "cy", 10);
    cJSON_AddNumberToObject(obj, "bx", 0);
    cJSON_AddNumberToObject(obj, "by", 0);
    cJSON_AddNumberToObject(obj, "x", cx);
    cJSON_AddNumberToObject(obj, "y", 0);
    cJSON_AddNumberToObject(obj, "w", 10);
    cJSON_AddNumberToObject(obj, "h", 10);
    cJSON_AddNumberToObject(obj, "dx", cx);
    cJSON_AddNumberToObject(obj, "dy", 10);
    cJSON_AddBoolToObject(obj, "active", active);
    return obj;
}
static void step(const char *id, double timestamp, int cx, int confidence, int maxConfidence) {
    cJSON* obj = tracker(id, timestamp, 1, cx, confidence, maxConfidence);
    CHECK(ProcessPaths(obj) == NULL);
    cJSON_Delete(obj);
}
static int cached_confidence(const char *id) {
    return cJSON_GetObjectItem(cJSON_GetObjectItem(PathCache, id), "confidence")->valueint;
}
static int exit_confidence(const char *id, double timestamp, int confidence, int maxConfidence) {
    cJSON* obj = tracker(id, timestamp, 0, 50, confidence, maxConfidence);
    cJSON* path = ProcessPaths(obj);
    CHECK(path);
    int result = cJSON_GetObjectItem(path, "confidence")->valueint;
    cJSON_Delete(path);
    cJSON_Delete(obj);
    return result;
}
/* classConfidence < 0: a path whose class never changed */
static cJSON* segment_since(const char *cls, int confidence, int classConfidence, int x) {
    cJSON* path = cJSON_CreateObject();
    cJSON_AddStringToObject(path, "class", cls);
    cJSON_AddNumberToObject(path, "confidence", confidence);
    if (classConfidence >= 0) cJSON_AddNumberToObject(path, "classConfidence", classConfidence);
    cJSON_AddNumberToObject(path, "age", 2);
    cJSON_AddNumberToObject(path, "dx", 0); cJSON_AddNumberToObject(path, "dy", 0);
    cJSON_AddNumberToObject(path, "bx", x); cJSON_AddNumberToObject(path, "by", 0);
    cJSON_AddNumberToObject(path, "timestamp", 1000);
    cJSON_AddNumberToObject(path, "dwell", 1);
    cJSON* arr = cJSON_AddArrayToObject(path, "path");
    for (int i = 0; i < 2; i++) {
        cJSON* point = cJSON_CreateObject();
        cJSON_AddNumberToObject(point, "x", x + 10 * i);
        cJSON_AddNumberToObject(point, "y", 0);
        cJSON_AddNumberToObject(point, "d", 1);
        cJSON_AddItemToArray(arr, point);
    }
    return path;
}
static cJSON* segment(const char *cls, int confidence, int x) { return segment_since(cls, confidence, -1, x); }
static const char* class_of(cJSON* path) { return cJSON_GetObjectItem(path, "class")->valuestring; }
static int class_confidence_of(cJSON* path) {
    cJSON* item = cJSON_GetObjectItem(path, "classConfidence");
    return item ? item->valueint : -1;
}
static cJSON* merged_of(const char *clsA, int confA, const char *clsB, int confB) {
    cJSON* a = segment(clsA, confA, 0);
    cJSON* b = segment(clsB, confB, 100);
    cJSON* merged = merge_paths(a, b, stitch_allow_class_switch);
    cJSON_Delete(a);
    cJSON_Delete(b);
    CHECK(merged);
    return merged;
}

int main(void) {
    /* The tracker's maxConfidence, also when only the exit message shows a higher one */
    step("7", 1000, 10, 40, 65);
    CHECK(cached_confidence("7") == 65);
    step("7", 2000, 30, 30, 65);
    CHECK(cached_confidence("7") == 65);
    CHECK(exit_confidence("7", 3000, 30, 80) == 80);

    /* Once valid, a tracker can move into an exclusion zone and keep reporting raw scores. */
    step("excluded", 1000, 10, 97, 62);
    CHECK(cached_confidence("excluded") == 62);
    step("excluded", 2000, 30, 98, 62);
    CHECK(cached_confidence("excluded") == 62);
    CHECK(exit_confidence("excluded", 3000, 99, 62) == 62);

    /* Without maxConfidence: the highest confidence seen, not the last */
    step("8", 1000, 10, 90, -1);
    step("8", 2000, 30, 60, -1);
    CHECK(cached_confidence("8") == 90);
    CHECK(exit_confidence("8", 3000, 50, -1) == 90);

    /* Stitched: the higher of the two; the class switches only when allowed */
    cJSON* merged = merged_of("Human", 55, "Car", 70);
    CHECK(cJSON_GetObjectItem(merged, "confidence")->valueint == 70);
    CHECK(strcmp(cJSON_GetObjectItem(merged, "class")->valuestring, "Human") == 0);
    cJSON_Delete(merged);
    merged = merged_of("Human", 70, "Human", 55);
    CHECK(cJSON_GetObjectItem(merged, "confidence")->valueint == 70);
    cJSON_Delete(merged);
    stitch_allow_class_switch = 1;
    merged = merged_of("Human", 55, "Car", 70);
    CHECK(cJSON_GetObjectItem(merged, "confidence")->valueint == 70);
    CHECK(strcmp(cJSON_GetObjectItem(merged, "class")->valuestring, "Car") == 0);
    cJSON_Delete(merged);

    /* A class change: confidence stays the highest over the path, classConfidence starts over */
    step("9", 1000, 10, 90, 90);
    CHECK(class_confidence_of(cJSON_GetObjectItem(PathCache, "9")) == -1);
    tracker_class = "Bike";
    step("9", 2000, 30, 55, 90);
    cJSON* changed = cJSON_GetObjectItem(PathCache, "9");
    CHECK(strcmp(class_of(changed), "Bike") == 0);
    CHECK(cached_confidence("9") == 90 && class_confidence_of(changed) == 55);
    step("9", 3000, 50, 60, 90);
    CHECK(class_confidence_of(changed) == 60);
    step("9", 4000, 70, 50, 90);
    CHECK(class_confidence_of(changed) == 60);
    tracker_class = "Human";

    /* The class switch compares how sure each segment is of its current class: a Bike segment
     * at 60 whose 90 was scored as Human loses to a Human segment at 85 */
    cJSON* a = segment_since("Bike", 90, 60, 0);
    cJSON* b = segment("Human", 85, 100);
    merged = merge_paths(a, b, stitch_allow_class_switch);
    CHECK(strcmp(class_of(merged), "Human") == 0);
    CHECK(cJSON_GetObjectItem(merged, "confidence")->valueint == 90);
    CHECK(class_confidence_of(merged) == 85);
    cJSON_Delete(merged);
    cJSON_Delete(a);
    cJSON_Delete(b);
    /* Same class: the surer of the two, dropped where it equals confidence */
    a = segment_since("Human", 90, 60, 0);
    b = segment("Human", 85, 100);
    merged = merge_paths(a, b, stitch_allow_class_switch);
    CHECK(cJSON_GetObjectItem(merged, "confidence")->valueint == 90 && class_confidence_of(merged) == 85);
    cJSON_Delete(merged);
    cJSON_Delete(b);
    b = segment("Human", 95, 100);
    merged = merge_paths(a, b, stitch_allow_class_switch);
    CHECK(cJSON_GetObjectItem(merged, "confidence")->valueint == 95 && class_confidence_of(merged) == -1);
    cJSON_Delete(merged);
    cJSON_Delete(a);
    cJSON_Delete(b);
    /* The first movement's peak (Truck 55) belongs to this class; the lifetime 95
     * predates the movement and was scored as Car. Bus 80 wins the stitch. */
    tracker_class = "Truck";
    tracker_class_confidence = 55;
    step("before-move", 2000, 10, 48, 95);
    cJSON* moving = cJSON_GetObjectItem(PathCache, "before-move");
    b = segment("Bus", 80, 100);
    merged = merge_paths(moving, b, stitch_allow_class_switch);
    CHECK(strcmp(class_of(merged), "Bus") == 0);
    cJSON_Delete(merged);

    /* A stationary peak may be first reported by the exit. It now beats Bus 80. */
    tracker_class_confidence = 93;
    cJSON* last = tracker("before-move", 3000, 0, 10, 47, 95);
    moving = ProcessPaths(last);
    CHECK(moving && class_confidence_of(moving) == 93);
    merged = merge_paths(moving, b, stitch_allow_class_switch);
    CHECK(strcmp(class_of(merged), "Truck") == 0);
    cJSON_Delete(last);
    cJSON_Delete(moving);
    cJSON_Delete(merged);
    cJSON_Delete(b);
    tracker_class_confidence = -1;
    tracker_class = "Human";
    stitch_allow_class_switch = 0;

    /* An exit finalizes the path whatever it reports, also distance and age 0 */
    step("10", 1000, 10, 80, 80);
    step("10", 2000, 30, 80, 80);
    cJSON* exit_message = tracker("10", 3000, 0, 30, 80, 80);
    cJSON_ReplaceItemInObject(exit_message, "distance", cJSON_CreateNumber(0));
    cJSON_ReplaceItemInObject(exit_message, "age", cJSON_CreateNumber(0));
    cJSON* finalized = ProcessPaths(exit_message);
    CHECK(finalized && !cJSON_GetObjectItem(PathCache, "10"));
    cJSON_Delete(finalized);
    cJSON_Delete(exit_message);
    /* An active message without them neither starts nor updates a path */
    cJSON* still = tracker("11", 1000, 1, 10, 80, 80);
    cJSON_ReplaceItemInObject(still, "distance", cJSON_CreateNumber(0));
    CHECK(ProcessPaths(still) == NULL && !cJSON_GetObjectItem(PathCache, "11"));
    cJSON_Delete(still);

    cJSON_Delete(PathCache);
    puts("PASS: path confidence is the highest during tracking, also when stitched; exits always finalize.");
    return 0;
}
''', sources=("cJSON.c",))
