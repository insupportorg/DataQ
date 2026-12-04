/*------------------------------------------------------------------
 *  Lens.c - per-lens settings of multilens cameras (see Lens.h)
 *
 *  Each lens sees its own view, so each has its own scene (filters,
 *  AOI, exclusions, cut-off), anomaly areas, stitch area and geospace
 *  calibration. This module stores them, serves them at the "lens"
 *  endpoint and applies them to ObjectDetection, Stitch and GeoSpace,
 *  re-applying only what changed so that editing one lens never
 *  restarts the trackers of another.
 *------------------------------------------------------------------*/

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <syslog.h>
#include <glib.h>
#include "ACAP.h"
#include "cJSON.h"
#include "Lens.h"
#include "ObjectDetection.h"
#include "GeoSpace.h"
#include "Stitch.h"

#define LOG(fmt, args...)      { syslog(LOG_INFO, fmt, ## args); printf(fmt, ## args); }
#define LOG_WARN(fmt, args...) { syslog(LOG_WARNING, fmt, ## args); printf(fmt, ## args); }
#define LOG_TRACE(fmt, args...) {}

/* The settings a lens has of its own */
static const char* const LENS_KEYS[] = { "scene", "anomaly", "stitch", "markers", "matrix" };
#define LENS_KEY_COUNT ((int)(sizeof(LENS_KEYS) / sizeof(LENS_KEYS[0])))

/* Recursive: Lens_Get locks too, and runs inside lens_sync_locked */
static GRecMutex lens_mutex;

static int  lens_capacity = 0;              /* Lenses 1..capacity are configured; 0 until Lens_Init */
static int  lens_active[LENS_MAX];          /* Lenses detection runs on */
static int  lens_active_count = 0;
static char lens_aspect[LENS_MAX + 1][24];  /* Empty: the device aspect */

/* Defaults for the keys a lens has not saved, derived from lens 1 */
static cJSON* lens_defaults = NULL;
static cJSON* lens_defaults_retired = NULL; /* Freed at the next rebuild, as a reader may still hold it */
static cJSON* lens_defaults_source = NULL;  /* Lens 1 scene and stitch the defaults were built from */

/* What was last applied per lens */
static cJSON* lens_applied[LENS_MAX + 1];

int Lens_Valid(int lens) {
    return lens >= 1 && lens <= LENS_MAX;
}

int Lens_Count(void) {
    return lens_active_count > 0 ? lens_active_count : 1;
}

int Lens_Number(int index) {
    if (lens_active_count <= 0 || index < 0 || index >= lens_active_count)
        return 1;
    return lens_active[index];
}

const char* Lens_Aspect(int lens) {
    if (Lens_Valid(lens) && lens_aspect[lens][0])
        return lens_aspect[lens];
    const char* device = ACAP_DEVICE_Prop("aspect");
    return device ? device : "16:9";
}

static cJSON* settings_root(void) {
    return ACAP_Get_Config("settings");
}

static void set_item(cJSON* object, const char* key, cJSON* value) {
    if (cJSON_GetObjectItem(object, key))
        cJSON_ReplaceItemInObject(object, key, value);
    else
        cJSON_AddItemToObject(object, key, value);
}

/* The lens's element in settings "lenses", created if asked for */
static cJSON* lens_element(int lens, int create) {
    cJSON* settings = settings_root();
    if (!settings)
        return NULL;
    cJSON* lenses = cJSON_GetObjectItem(settings, "lenses");
    if (!lenses || !cJSON_IsArray(lenses)) {
        if (!create)
            return NULL;
        lenses = cJSON_CreateArray();
        set_item(settings, "lenses", lenses);
    }
    cJSON* item = NULL;
    cJSON_ArrayForEach(item, lenses) {
        cJSON* number = cJSON_GetObjectItem(item, "lens");
        if (number && cJSON_IsNumber(number) && number->valueint == lens)
            return item;
    }
    if (!create)
        return NULL;
    item = cJSON_CreateObject();
    cJSON_AddNumberToObject(item, "lens", lens);
    cJSON_AddItemToArray(lenses, item);
    return item;
}

/* Same filters as lens 1, but none of its geometry: that was drawn on another view */
static cJSON* lens_build_defaults(cJSON* scene1, cJSON* stitch1) {
    cJSON* defaults = cJSON_CreateObject();

    cJSON* scene = scene1 ? cJSON_Duplicate(scene1, 1) : cJSON_CreateObject();
    set_item(scene, "aoi_polygon", cJSON_CreateArray());
    set_item(scene, "exclusions", cJSON_CreateArray());
    cJSON_DeleteItemFromObject(scene, "aoi");
    cJSON* cutoff = cJSON_GetObjectItem(scene, "cutoff");
    if (cutoff)
        set_item(cutoff, "active", cJSON_CreateFalse());
    cJSON_AddItemToObject(defaults, "scene", scene);

    cJSON* stitch = stitch1 ? cJSON_Duplicate(stitch1, 1) : cJSON_CreateObject();
    set_item(stitch, "x1", cJSON_CreateNumber(250));
    set_item(stitch, "x2", cJSON_CreateNumber(750));
    set_item(stitch, "y1", cJSON_CreateNumber(250));
    set_item(stitch, "y2", cJSON_CreateNumber(750));
    cJSON_AddItemToObject(defaults, "stitch", stitch);

    cJSON_AddItemToObject(defaults, "anomaly", cJSON_CreateObject());
    cJSON_AddItemToObject(defaults, "markers", cJSON_CreateArray());
    cJSON_AddItemToObject(defaults, "matrix", cJSON_CreateArray());
    return defaults;
}

/* Call with lens_mutex held */
static void lens_refresh_defaults_locked(void) {
    cJSON* settings = settings_root();
    cJSON* scene1 = settings ? cJSON_GetObjectItem(settings, "scene") : NULL;
    cJSON* stitch1 = settings ? cJSON_GetObjectItem(settings, "stitch") : NULL;
    cJSON* source = cJSON_CreateObject();
    cJSON_AddItemToObject(source, "scene", scene1 ? cJSON_Duplicate(scene1, 1) : cJSON_CreateNull());
    cJSON_AddItemToObject(source, "stitch", stitch1 ? cJSON_Duplicate(stitch1, 1) : cJSON_CreateNull());
    if (lens_defaults && lens_defaults_source && cJSON_Compare(source, lens_defaults_source, 1)) {
        cJSON_Delete(source);
        return;
    }
    if (lens_defaults_retired)
        cJSON_Delete(lens_defaults_retired);
    lens_defaults_retired = lens_defaults;
    lens_defaults = lens_build_defaults(scene1, stitch1);
    if (lens_defaults_source)
        cJSON_Delete(lens_defaults_source);
    lens_defaults_source = source;
}

cJSON* Lens_Get(int lens, const char* key) {
    if (!key)
        return NULL;
    cJSON* settings = settings_root();
    if (!Lens_Valid(lens) || lens == 1)
        return settings ? cJSON_GetObjectItem(settings, key) : NULL;
    g_rec_mutex_lock(&lens_mutex);
    cJSON* element = lens_element(lens, 0);
    cJSON* value = element ? cJSON_GetObjectItem(element, key) : NULL;
    if (!value && lens_defaults)
        value = cJSON_GetObjectItem(lens_defaults, key);
    g_rec_mutex_unlock(&lens_mutex);
    return value;
}

static int lens_changed(cJSON* applied, const char* key, cJSON* value) {
    cJSON* old = cJSON_GetObjectItem(applied, key);
    if (!old && !value)
        return 0;
    if (!old || !value)
        return 1;
    return !cJSON_Compare(old, value, 1);
}

static void lens_remember(cJSON* applied, const char* key, cJSON* value) {
    if (value)
        set_item(applied, key, cJSON_Duplicate(value, 1));
    else
        cJSON_DeleteItemFromObject(applied, key);
}

/* Applies what changed since the last call, or everything when forced.
 * Call with lens_mutex held. */
static void lens_sync_locked(int force) {
    lens_refresh_defaults_locked();
    for (int lens = 1; lens <= lens_capacity; ++lens) {
        if (!lens_applied[lens])
            lens_applied[lens] = cJSON_CreateObject();
        cJSON* applied = lens_applied[lens];

        cJSON* scene = Lens_Get(lens, "scene");
        if (force || lens_changed(applied, "scene", scene)) {
            if (scene)
                ObjectDetection_Config(lens, scene, Lens_Aspect(lens));
            lens_remember(applied, "scene", scene);
        }

        cJSON* stitch = Lens_Get(lens, "stitch");
        if (force || lens_changed(applied, "stitch", stitch)) {
            if (stitch)
                Stitch_Settings(lens, stitch);
            lens_remember(applied, "stitch", stitch);
        }

        cJSON* markers = Lens_Get(lens, "markers");
        cJSON* matrix = Lens_Get(lens, "matrix");
        if (force || lens_changed(applied, "markers", markers) || lens_changed(applied, "matrix", matrix)) {
            /* A matrix counts only with the markers it was computed from */
            int calibrated = markers && cJSON_IsArray(markers) && cJSON_GetArraySize(markers) > 0;
            GeoSpace_Matrix(lens, calibrated ? matrix : NULL);
            lens_remember(applied, "markers", markers);
            lens_remember(applied, "matrix", matrix);
        }
    }
}

void Lens_Settings_Updated(const char* service, cJSON* data) {
    (void)data;
    if (lens_capacity == 0 || !service)
        return;   /* Lens_Init applies everything */
    if (strcmp(service, "scene") && strcmp(service, "stitch") && strcmp(service, "markers") &&
        strcmp(service, "matrix") && strcmp(service, "lenses"))
        return;
    g_rec_mutex_lock(&lens_mutex);
    lens_sync_locked(0);
    g_rec_mutex_unlock(&lens_mutex);
}

/*------------------------------------------------------------------
 * GET  lens?id=N  -> {"lens":N,"scene":..,"anomaly":..,"stitch":..,"markers":..,"matrix":..}
 * POST lens?id=N  <- any of those keys; saved for lens N and applied
 *------------------------------------------------------------------*/
static void Lens_HTTP(const ACAP_HTTP_Response response, const ACAP_HTTP_Request request) {
    const char* method = ACAP_HTTP_Get_Method(request);
    char* idParam = ACAP_HTTP_Request_Param(request, "id");
    int lens = idParam ? atoi(idParam) : 1;
    free(idParam);
    int capacity = lens_capacity > 0 ? lens_capacity : 1;
    if (!Lens_Valid(lens) || lens > capacity) {
        ACAP_HTTP_Respond_Error(response, 400, "Invalid lens");
        return;
    }

    if (!method || strcmp(method, "GET") == 0) {
        cJSON* reply = cJSON_CreateObject();
        cJSON_AddNumberToObject(reply, "lens", lens);
        g_rec_mutex_lock(&lens_mutex);
        for (int k = 0; k < LENS_KEY_COUNT; ++k) {
            cJSON* value = Lens_Get(lens, LENS_KEYS[k]);
            cJSON_AddItemToObject(reply, LENS_KEYS[k], value ? cJSON_Duplicate(value, 1) : cJSON_CreateNull());
        }
        g_rec_mutex_unlock(&lens_mutex);
        ACAP_HTTP_Respond_JSON(response, reply);
        cJSON_Delete(reply);
        return;
    }

    if (strcmp(method, "POST") != 0) {
        ACAP_HTTP_Respond_Error(response, 405, "Method Not Allowed - Use GET or POST");
        return;
    }
    const char* contentType = ACAP_HTTP_Get_Content_Type(request);
    if (!contentType || strncmp(contentType, "application/json", 16) != 0) {
        ACAP_HTTP_Respond_Error(response, 415, "Unsupported Media Type - Use application/json");
        return;
    }
    const char* body = ACAP_HTTP_Get_Body(request);
    if (!body || ACAP_HTTP_Get_Body_Length(request) == 0) {
        ACAP_HTTP_Respond_Error(response, 400, "Missing POST data");
        return;
    }
    cJSON* params = cJSON_Parse(body);
    if (!params || !cJSON_IsObject(params)) {
        if (params)
            cJSON_Delete(params);
        ACAP_HTTP_Respond_Error(response, 400, "Invalid JSON data");
        return;
    }

    int updated = 0;
    g_rec_mutex_lock(&lens_mutex);
    cJSON* settings = settings_root();
    for (int k = 0; settings && k < LENS_KEY_COUNT; ++k) {
        cJSON* value = cJSON_GetObjectItem(params, LENS_KEYS[k]);
        if (!value)
            continue;
        cJSON* target = lens == 1 ? settings : lens_element(lens, 1);
        if (!target)
            continue;
        set_item(target, LENS_KEYS[k], cJSON_Duplicate(value, 1));
        updated++;
    }
    if (updated) {
        ACAP_FILE_Write("localdata/settings.json", settings);
        lens_sync_locked(0);
    }
    g_rec_mutex_unlock(&lens_mutex);
    cJSON_Delete(params);

    if (!updated) {
        ACAP_HTTP_Respond_Error(response, 400, "No lens settings in request");
        return;
    }
    LOG("Lens %d settings updated (%d keys)\n", lens, updated);
    ACAP_HTTP_Respond_Text(response, "Lens settings updated");
}

/* Lens N's sensor is image source I(N-1). Verify on multisensor hardware. */
static int lens_image_source(int lens) {
    return lens - 1;
}

static void lens_read_aspect(int lens) {
    char request[128];
    snprintf(request, sizeof(request),
             "param.cgi?action=list&group=root.ImageSource.I%d.Sensor.AspectRatio", lens_image_source(lens));
    char* response = ACAP_VAPIX_Get(request);
    if (!response)
        return;
    const char* value = strchr(response, '=');
    int w = 0, h = 0;
    if (value && sscanf(value + 1, "%d:%d", &w, &h) == 2 && w > 0 && h > 0)
        snprintf(lens_aspect[lens], sizeof(lens_aspect[lens]), "%d:%d", w, h);
    free(response);
}

void Lens_Init(int capacity) {
    if (capacity < 1) capacity = 1;
    if (capacity > LENS_MAX) capacity = LENS_MAX;
    /* Lens 1 keeps the device aspect, as before multilens support */
    for (int lens = 2; lens <= capacity; ++lens) {
        lens_read_aspect(lens);
        LOG("Lens %d aspect: %s\n", lens, Lens_Aspect(lens));
    }
    g_rec_mutex_lock(&lens_mutex);
    lens_capacity = capacity;
    lens_sync_locked(1);
    g_rec_mutex_unlock(&lens_mutex);
    ACAP_HTTP_Node("lens", Lens_HTTP);
    LOG("Lens settings applied for %d lens(es)\n", capacity);
}

void Lens_Set_Active(const int* lenses, int count) {
    g_rec_mutex_lock(&lens_mutex);
    lens_active_count = 0;
    for (int i = 0; lenses && i < count && lens_active_count < LENS_MAX; ++i) {
        if (Lens_Valid(lenses[i]))
            lens_active[lens_active_count++] = lenses[i];
    }
    if (lens_active_count == 0) {
        lens_active[0] = 1;
        lens_active_count = 1;
    }
    g_rec_mutex_unlock(&lens_mutex);

    /* Served by GET app as device.lenses */
    cJSON* list = cJSON_CreateArray();
    for (int i = 0; i < lens_active_count; ++i) {
        cJSON* item = cJSON_CreateObject();
        cJSON_AddNumberToObject(item, "lens", lens_active[i]);
        cJSON_AddStringToObject(item, "aspect", Lens_Aspect(lens_active[i]));
        cJSON_AddItemToArray(list, item);
    }
    cJSON* device = ACAP_Get_Config("device");
    if (device)
        set_item(device, "lenses", list);
    else
        cJSON_Delete(list);
    ACAP_STATUS_SetNumber("objectdetection", "lenses", lens_active_count);
    LOG("Object detection lenses: %d\n", lens_active_count);
}
