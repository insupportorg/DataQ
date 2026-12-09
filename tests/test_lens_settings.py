"""Exercise per-lens saves and legacy settings updates with the production cJSON store."""
from native_harness import APP, function, run

lens = (APP / "Lens.c").read_text(encoding="utf-8-sig")
backend = lens[lens.index("static const char* const LENS_KEYS"):]
legacy = function((APP / "ACAP.c").read_text(encoding="utf-8-sig"),
                  "ACAP_ENDPOINT_settings(const ACAP_HTTP_Response")

run(r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "Lens.h"
#define LOG(...)
#define LOG_TRACE(...)
#define LOG_WARN(...)
typedef struct { const char *id, *body; } Request;
typedef Request* ACAP_HTTP_Request;
typedef int* ACAP_HTTP_Response;
static cJSON *app, *disk;
static int (*prepare_settings)(cJSON*);
static int reported_lenses;
static void ACAP_Settings_Set_Prepare(int (*prepare)(cJSON*)) { prepare_settings = prepare; }
static void ACAP_STATUS_SetNumber(const char *group, const char *name, int n) { reported_lenses = n; }
static int depth, writable = 1, resets[LENS_MAX + 1], matrix_size[LENS_MAX + 1];
static void (*ACAP_UpdateCallback)(const char*, cJSON*);
static void ACAP_Settings_Lock(void) { ++depth; }
static void ACAP_Settings_Unlock(void) { assert(depth > 0); --depth; }
static cJSON* ACAP_Get_Config(const char *key) { assert(depth); return cJSON_GetObjectItem(app, key); }
static const char* ACAP_DEVICE_Prop(const char *key) { return "16:9"; }
static char* ACAP_VAPIX_Get(const char *url) { return NULL; }
static void ObjectDetection_Config(int lens, cJSON *scene, const char *aspect) { ++resets[lens]; }
static void Stitch_Settings(int lens, cJSON *stitch) {}
static void GeoSpace_Matrix(int lens, cJSON *matrix) { matrix_size[lens] = cJSON_GetArraySize(matrix); }
static int ACAP_FILE_Write(const char *path, cJSON *settings) {
    assert(depth && strcmp(path, "localdata/settings.json") == 0);
    if (!writable) return 0;
    cJSON_Delete(disk);
    disk = cJSON_Duplicate(settings, 1);
    return 1;
}
static void ACAP_HTTP_Node(const char *name, void (*handler)(ACAP_HTTP_Response, ACAP_HTTP_Request)) {}
static const char* ACAP_HTTP_Get_Method(Request *r) { return "POST"; }
static char* ACAP_HTTP_Request_Param(Request *r, const char *name) {
    char *id = malloc(strlen(r->id) + 1);
    return strcpy(id, r->id);
}
static const char* ACAP_HTTP_Get_Content_Type(Request *r) { return "application/json"; }
static const char* ACAP_HTTP_Get_Body(Request *r) { return r->body; }
static size_t ACAP_HTTP_Get_Body_Length(Request *r) { return strlen(r->body); }
static void ACAP_HTTP_Respond_Text(int *status, const char *text) { *status = 200; }
static void ACAP_HTTP_Respond_JSON(int *status, cJSON *data) { *status = 200; }
static void ACAP_HTTP_Respond_Error(int *status, int code, const char *text) { *status = code; }
''' + backend + "\nstatic void\n" + legacy + r'''

static int post(const char *id, const char *body) {
    int status = 0;
    Request request = { id, body };
    if (id) Lens_HTTP(&status, &request);
    else ACAP_ENDPOINT_settings(&status, &request);
    assert(depth == 0);
    return status;
}
static void expect(int lens, const char *key, const char *json) {
    cJSON *value = Lens_Get(lens, key), *expected = cJSON_Parse(json);
    assert(cJSON_Compare(value, expected, 1));
    cJSON_Delete(expected);
    cJSON_Delete(value);
}
int main(void) {
    app = cJSON_Parse("{\"settings\":{\"scene\":{\"confidence\":30,\"rotation\":90,\"cog\":2},\"anomaly\":{},"
                      "\"stitch\":{},\"matrix\":[],\"markers\":[],\"lenses\":[]}}");
    cJSON* device = cJSON_AddObjectToObject(app, "device");
    ACAP_UpdateCallback = Lens_Settings_Updated;
    Lens_Init(2);
    assert(resets[1] == 1 && resets[2] == 1);
    const int active[] = {1, 2};
    Lens_Set_Active(active, 2);
    assert(reported_lenses == 2 && Lens_Count() == 2 && Lens_Number(1) == 2);
    Lens_Set_Active(NULL, 0);
    cJSON* listed = cJSON_GetObjectItem(device, "lenses");
    assert(reported_lenses == 0 && Lens_Count() == 0 && cJSON_IsArray(listed) && !listed->child);
    /* Lens 2 takes lens 1's filters, not how lens 1 is mounted */
    expect(2, "scene", "{\"confidence\":30,\"rotation\":0,\"cog\":1,\"aoi_polygon\":[],\"exclusions\":[]}");

    /* A failed save of the settings endpoint changes nothing */
    writable = 0;
    assert(post(NULL, "{\"scene\":{\"confidence\":70}}") == 500);
    expect(1, "scene", "{\"confidence\":30,\"rotation\":90,\"cog\":2}");
    assert(resets[1] == 1);
    writable = 1;

    assert(post(NULL, "{\"scene\":{\"confidence\":60},\"matrix\":[1,0,0,0,1,0,0,0,1]}") == 200);
    assert(resets[1] == 2 && resets[2] == 1 && matrix_size[1] == 9);
    expect(1, "scene", "{\"confidence\":60}");
    cJSON *saved_lens = cJSON_GetArrayItem(cJSON_GetObjectItem(disk, "lenses"), 0);
    cJSON *saved_scene = cJSON_GetObjectItem(saved_lens, "scene");
    assert(cJSON_GetObjectItem(saved_scene, "confidence")->valueint == 30);
    assert(cJSON_GetObjectItem(saved_scene, "rotation")->valueint == 0);

    assert(post("2", "{\"anomaly\":{\"threshold\":1}}") == 200);
    cJSON *snapshot = Lens_Get(2, "anomaly");
    assert(post(NULL, "{\"lenses\":[{\"lens\":2,\"anomaly\":{\"threshold\":2}}]}") == 200);
    assert(cJSON_GetObjectItem(snapshot, "threshold")->valueint == 1);
    cJSON_Delete(snapshot);
    expect(2, "anomaly", "{\"threshold\":2}");
    assert(resets[2] == 1);
    /* A restart reads the normalized filters from disk after a partial restore. */
    assert(cJSON_Compare(disk, cJSON_GetObjectItem(app, "settings"), 1));
    saved_lens = cJSON_GetArrayItem(cJSON_GetObjectItem(disk, "lenses"), 0);
    saved_scene = cJSON_GetObjectItem(saved_lens, "scene");
    assert(cJSON_GetObjectItem(saved_scene, "confidence")->valueint == 30);

    const char *calibration = "{\"markers\":[[0,0,1,2]],\"matrix\":[1,0,0,0,1,0,0,0,1]}";
    writable = 0;
    assert(post("2", calibration) == 500);
    expect(2, "markers", "[]");
    expect(2, "matrix", "[]");
    assert(!matrix_size[2]);
    writable = 1;
    assert(post("2", calibration) == 200);
    assert(matrix_size[2] == 9);
    assert(cJSON_Compare(disk, cJSON_GetObjectItem(app, "settings"), 1));
    assert(post("2", "{\"unknown\":1}") == 400);
    assert(post(NULL, "{\"matrix\":[]}") == 200);
    assert(!matrix_size[1] && matrix_size[2] == 9);
    puts("PASS: independent lens defaults, owned snapshots, matrix-only updates and transactional saves.");
    return 0;
}
''', sources=("cJSON.c",))
