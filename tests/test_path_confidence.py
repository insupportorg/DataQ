"""A path's confidence is its highest during tracking. python tests/test_path_confidence.py"""
from native_harness import APP, function, run

main = (APP / "main.c").read_text(encoding="utf-8-sig")
paths = "\n".join(function(main, signature) for signature in (
    "static void Path_Add_Box_From(",
    "static void Path_Add_Box(",
    "static int Path_Tracker_Confidence(",
    "static void Path_Raise_Confidence(",
    "cJSON* ProcessPaths(",
))
stitch = (APP / "Stitch.c").read_text(encoding="utf-8-sig")
merge = function(stitch, "static double point_distance(") + "\n" + function(stitch, "static cJSON* merge_paths(")

run(r'''
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "Failed: %s at %d\n", #condition, __LINE__); exit(1); } } while (0)
int GeoSpace_transform(int x, int y, double *lat, double *lon) { (void)x; (void)y; (void)lat; (void)lon; return 0; }
double ACAP_DEVICE_Timestamp(void) { return 5000; }
cJSON* PathCache;
static int stitch_allow_class_switch = 0;
''' + paths + "\n" + merge + r'''

/* maxConfidence < 0: a message without it */
static cJSON* tracker(const char *id, double timestamp, int active, int cx, int confidence, int maxConfidence) {
    cJSON* obj = cJSON_CreateObject();
    cJSON_AddStringToObject(obj, "id", id);
    cJSON_AddStringToObject(obj, "class", "Human");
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
static cJSON* segment(const char *cls, int confidence, int x) {
    cJSON* path = cJSON_CreateObject();
    cJSON_AddStringToObject(path, "class", cls);
    cJSON_AddNumberToObject(path, "confidence", confidence);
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
static cJSON* merged_of(const char *clsA, int confA, const char *clsB, int confB) {
    cJSON* a = segment(clsA, confA, 0);
    cJSON* b = segment(clsB, confB, 100);
    cJSON* merged = merge_paths(a, b);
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

    cJSON_Delete(PathCache);
    puts("PASS: path confidence is the highest during tracking, also when stitched.");
    return 0;
}
''', sources=("cJSON.c",))
