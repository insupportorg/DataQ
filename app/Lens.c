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

static int  lens_capacity = 0;              /* Lenses 1..capacity are configured; 0 until Lens_Init */
static int  lens_active[LENS_MAX];          /* Lenses detection runs on */
static int  lens_active_count = 0;
static char lens_aspect[LENS_MAX + 1][24];  /* Empty: the device aspect */

/* Defaults for the keys a lens has not saved, derived from lens 1 */
static cJSON* lens_defaults = NULL;

/* What was last applied per lens */
static cJSON* lens_applied[LENS_MAX + 1];

int Lens_Valid(int lens) {
    return lens >= 1 && lens <= LENS_MAX;
}

void Lens_Add_To_Payload(cJSON* payload, int lens) {
    cJSON_AddNumberToObject(payload, "lens", lens - 1);
}

int Lens_Of_Payload(const cJSON* payload) {
    const cJSON* index = cJSON_GetObjectItem(payload, "lens");
    return cJSON_IsNumber(index) ? index->valueint + 1 : 1;
}

int Lens_Count(void) {
    return lens_active_count;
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

/* Takes ownership, also on failure. */
static int set_item(cJSON* object, const char* key, cJSON* value) {
    int ok = cJSON_GetObjectItem(object, key) ? cJSON_ReplaceItemInObject(object, key, value)
                                            : cJSON_AddItemToObject(object, key, value);
    if (!ok)
        cJSON_Delete(value);
    return ok;
}

/* The lens's element in settings "lenses", created if asked for */
static cJSON* lens_element(cJSON* settings, int lens, int create) {
    if (!settings)
        return NULL;
    cJSON* lenses = cJSON_GetObjectItem(settings, "lenses");
    if (!lenses || !cJSON_IsArray(lenses)) {
        if (!create)
            return NULL;
        lenses = cJSON_CreateArray();
        if (!set_item(settings, "lenses", lenses))
            return NULL;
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
    if (!cJSON_AddNumberToObject(item, "lens", lens)) {
        cJSON_Delete(item);
        return NULL;
    }
    if (!cJSON_AddItemToArray(lenses, item)) {
        cJSON_Delete(item);
        return NULL;
    }
    return item;
}

/* Same filters as lens 1, but none of its geometry: that was drawn on another view.
 * Rotation and COG describe how lens 1 is mounted, so a new lens starts from the
 * app defaults (settings/settings.json) instead. */
static cJSON* lens_build_defaults(cJSON* scene1, cJSON* stitch1) {
    cJSON* defaults = cJSON_CreateObject();

    cJSON* scene = scene1 ? cJSON_Duplicate(scene1, 1) : cJSON_CreateObject();
    set_item(scene, "aoi_polygon", cJSON_CreateArray());
    set_item(scene, "exclusions", cJSON_CreateArray());
    set_item(scene, "rotation", cJSON_CreateNumber(0));
    set_item(scene, "cog", cJSON_CreateNumber(1));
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

/* Call with the settings lock held. */
static cJSON* lens_value(int lens, const char* key) {
    cJSON* settings = settings_root();
    if (!Lens_Valid(lens) || lens == 1)
        return settings ? cJSON_GetObjectItem(settings, key) : NULL;
    cJSON* element = lens_element(settings, lens, 0);
    cJSON* value = element ? cJSON_GetObjectItem(element, key) : NULL;
    if (!value && lens_defaults)
        value = cJSON_GetObjectItem(lens_defaults, key);
    return value;
}

cJSON* Lens_Get(int lens, const char* key) {
    ACAP_Settings_Lock();
    cJSON* copy = cJSON_Duplicate(lens_value(lens, key), 1);
    ACAP_Settings_Unlock();
    return copy;
}

/* Materialize inherited filters in the tree being saved so the same values
 * are applied now and after a restart. Caller holds the settings lock. */
static int lens_seed_filters(cJSON* settings) {
    for (int lens = 2; lens <= lens_capacity; ++lens) {
        cJSON* element = lens_element(settings, lens, 1);
        if (!element)
            return 0;
        if (!cJSON_GetObjectItem(element, "scene") &&
            !set_item(element, "scene", cJSON_Duplicate(cJSON_GetObjectItem(lens_defaults, "scene"), 1)))
            return 0;
        if (!cJSON_GetObjectItem(element, "stitch") &&
            !set_item(element, "stitch", cJSON_Duplicate(cJSON_GetObjectItem(lens_defaults, "stitch"), 1)))
            return 0;
    }
    return 1;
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
 * Call with the settings lock held. */
static void lens_sync_locked(int force) {
    for (int lens = 1; lens <= lens_capacity; ++lens) {
        if (!lens_applied[lens])
            lens_applied[lens] = cJSON_CreateObject();
        cJSON* applied = lens_applied[lens];

        cJSON* scene = lens_value(lens, "scene");
        if (force || lens_changed(applied, "scene", scene)) {
            if (scene)
                ObjectDetection_Config(lens, scene, Lens_Aspect(lens));
            lens_remember(applied, "scene", scene);
        }

        cJSON* stitch = lens_value(lens, "stitch");
        if (force || lens_changed(applied, "stitch", stitch)) {
            if (stitch)
                Stitch_Settings(lens, stitch);
            lens_remember(applied, "stitch", stitch);
        }

        cJSON* matrix = lens_value(lens, "matrix");
        if (force || lens_changed(applied, "matrix", matrix)) {
            GeoSpace_Matrix(lens, matrix);
            lens_remember(applied, "matrix", matrix);
        }
    }
}

void Lens_Settings_Updated(const char* service, cJSON* data) {
    (void)data;
    if (!service || (strcmp(service, "scene") && strcmp(service, "stitch") &&
        strcmp(service, "matrix") && strcmp(service, "lenses")))
        return;
    ACAP_Settings_Lock();
    if (lens_capacity)
        lens_sync_locked(0);
    ACAP_Settings_Unlock();
}

/* Install a staged, already named item without allocating after the disk write.
 * All keys passed here are string literals. */
static void install_saved_item(cJSON* settings, cJSON* staged, const char* key) {
    cJSON* value = cJSON_DetachItemFromObject(staged, key);
    cJSON* old = cJSON_GetObjectItem(settings, key);
    if (old)
        cJSON_ReplaceItemViaPointer(settings, old, value);
    else
        cJSON_AddItemToObjectCS(settings, key, value);
}

/* Stage the edit so a failed save leaves the running configuration intact. */
static int lens_save(int lens, cJSON* params) {
    cJSON* settings = settings_root();
    cJSON* staged = cJSON_Duplicate(settings, 1);
    cJSON* target = lens == 1 ? staged : lens_element(staged, lens, 1);
    int updated = 0;
    for (int k = 0; k < LENS_KEY_COUNT; ++k) {
        const char* key = LENS_KEYS[k];
        cJSON* value = cJSON_GetObjectItem(params, key);
        if (value) {
            if (!set_item(target, key, cJSON_Duplicate(value, 1))) {
                updated = -1;
                break;
            }
            ++updated;
        }
    }
    if (updated > 0 && !ACAP_FILE_Write("localdata/settings.json", staged))
        updated = -1;
    if (updated > 0) {
        if (lens == 1) {
            for (int k = 0; k < LENS_KEY_COUNT; ++k) {
                const char* key = LENS_KEYS[k];
                if (cJSON_GetObjectItem(params, key))
                    install_saved_item(settings, staged, key);
            }
        } else {
            install_saved_item(settings, staged, "lenses");
        }
        lens_sync_locked(0);
    }
    cJSON_Delete(staged);
    return updated;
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
        ACAP_Settings_Lock();
        for (int k = 0; k < LENS_KEY_COUNT; ++k) {
            cJSON* value = lens_value(lens, LENS_KEYS[k]);
            cJSON_AddItemToObject(reply, LENS_KEYS[k], value ? cJSON_Duplicate(value, 1) : cJSON_CreateNull());
        }
        ACAP_Settings_Unlock();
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

    ACAP_Settings_Lock();
    int updated = lens_save(lens, params);
    ACAP_Settings_Unlock();
    cJSON_Delete(params);

    if (updated < 0) {
        ACAP_HTTP_Respond_Error(response, 500, "Failed to save lens settings");
        return;
    }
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
    ACAP_Settings_Lock();
    lens_capacity = capacity;
    cJSON* settings = settings_root();
    lens_defaults = lens_build_defaults(cJSON_GetObjectItem(settings, "scene"),
                                        cJSON_GetObjectItem(settings, "stitch"));
    if (!lens_seed_filters(settings))
        LOG_WARN("Could not initialize inherited lens filters\n");
    ACAP_Settings_Set_Prepare(lens_seed_filters);
    lens_sync_locked(1);
    ACAP_Settings_Unlock();
    ACAP_HTTP_Node("lens", Lens_HTTP);
    LOG("Lens settings applied for %d lens(es)\n", capacity);
}

void Lens_Set_Active(const int* lenses, int count) {
    ACAP_Settings_Lock();
    lens_active_count = 0;
    for (int i = 0; lenses && i < count && lens_active_count < LENS_MAX; ++i) {
        if (Lens_Valid(lenses[i]))
            lens_active[lens_active_count++] = lenses[i];
    }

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
    ACAP_Settings_Unlock();
    ACAP_STATUS_SetNumber("objectdetection", "lenses", lens_active_count);
    LOG("Object detection lenses: %d\n", lens_active_count);
}
