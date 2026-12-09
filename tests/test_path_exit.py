"""Path durations cover birth through exit. python tests/test_path_exit.py"""
from native_harness import APP, LENS_PAYLOAD, function, run

source = (APP / "main.c").read_text(encoding="utf-8-sig")
helpers = "\n".join(function(source, signature) for signature in (
    "static void Path_Add_Box_From(",
    "static void Path_Add_Box(",
    "static int Path_Tracker_Confidence(",
    "static void Path_Raise_Confidence(",
    "static void Path_Update_Class(",
    "cJSON* ProcessPaths(",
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
''' + LENS_PAYLOAD + helpers + r'''
static cJSON* tracker(double timestamp, double previous, int active, int cx) {
    cJSON* obj = cJSON_CreateObject();
    cJSON_AddStringToObject(obj, "id", "7");
    cJSON_AddStringToObject(obj, "class", "Human");
    cJSON_AddNumberToObject(obj, "confidence", 90);
    cJSON_AddNumberToObject(obj, "age", 2);
    cJSON_AddNumberToObject(obj, "distance", 2);
    cJSON_AddNumberToObject(obj, "timestamp", timestamp);
    cJSON_AddNumberToObject(obj, "previousTimestamp", previous);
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
static void step(double timestamp, double previous, int active, int cx) {
    cJSON* obj = tracker(timestamp, previous, active, cx);
    cJSON* path = ProcessPaths(obj);
    CHECK(path == NULL);
    cJSON_Delete(obj);
}
int main(void) {
    step(1000, 1000, 1, 10);
    step(2000, 1000, 1, 30);

    cJSON* exit_tracker = tracker(2000, 1000, 0, 30);
    cJSON* path = ProcessPaths(exit_tracker);
    CHECK(cJSON_GetObjectItem(exit_tracker, "timestamp")->valuedouble == 2000);
    CHECK(path);
    cJSON* points = cJSON_GetObjectItem(path, "path");
    CHECK(cJSON_GetArraySize(points) == 3);
    cJSON* last = cJSON_GetArrayItem(points, 2);
    CHECK(cJSON_GetObjectItem(last, "d")->valuedouble == 4);
    CHECK(cJSON_GetObjectItem(path, "dwell")->valuedouble == 4);
    cJSON_Delete(path);
    cJSON_Delete(exit_tracker);

    /* Born at 1 s, stays until 4 s, then moves twice before exiting at 5 s. */
    step(4000, 1000, 1, 100);
    step(4200, 4000, 1, 200);
    exit_tracker = tracker(4200, 4200, 0, 200);
    path = ProcessPaths(exit_tracker);
    CHECK(path);
    points = cJSON_GetObjectItem(path, "path");
    CHECK(cJSON_GetArraySize(points) == 3);
    CHECK(cJSON_GetObjectItem(cJSON_GetArrayItem(points, 0), "d")->valuedouble == 3);
    CHECK(cJSON_GetObjectItem(cJSON_GetArrayItem(points, 1), "d")->valuedouble == 0.2);
    CHECK(cJSON_GetObjectItem(cJSON_GetArrayItem(points, 2), "d")->valuedouble == 0.8);
    CHECK(cJSON_GetObjectItem(path, "dwell")->valuedouble == 3);
    cJSON_Delete(path);
    cJSON_Delete(exit_tracker);
    cJSON_Delete(PathCache);

    puts("PASS: path point durations cover the first move and final exit.");
    return 0;
}
''', sources=("cJSON.c",))
