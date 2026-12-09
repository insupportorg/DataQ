#ifndef VOD_H
#define VOD_H

#include <stdbool.h>
#include <stddef.h>
#include "cJSON.h"

#ifdef __cplusplus
extern "C" {
#endif

// Most lenses (VOD channels) subscribed at once. Lens numbers are 1-based.
#define VOD_MAX_LENSES 8

typedef struct {
    char *name;   // Attribute type name
    char *value;  // Attribute value (class name)
} vod_attribute_t;

typedef struct {
    char id[32];        // String version of unique id. With several lenses: track id * 10 + lens - 1
    float confidence;   // Score of the last accepted detection
    int type;           // Class type (id) of the last accepted detection
    char class_name[64];// Class name of the type
    int x, y, w, h;     // [0..1000] coordinates, top-left origo
    vod_attribute_t *attributes; // Array of attributes (type/value pairs)
    size_t num_attributes;
    bool active;        // True if tracked, false if deleted
    bool updated;       // True if a detection was accepted this scene, false if repeated unchanged
} vod_object_t;

// Callback signature: called with the lens and the list of its current objects
typedef void (*vod_callback_t)(int lens, const vod_object_t *objects, size_t num_objects, void *user_data);

/**
 * Initialize VOD and start a worker to subscribe to lenses 1..lenses.
 * @param cb         Callback to receive detected objects.
 * @param user_data  User pointer passed to callback.
 * @param lenses     The VOD_Lens_Capacity() that the lens settings were applied for.
 *                   Query it once: it can differ between calls (1 when the query fails).
 * @param changed    Called on the main loop after subscription changes. Read VOD_Lenses for the active set.
 * @return 0 when startup was scheduled, negative on initialization error.
 */
int VOD_Init(vod_callback_t cb, void *user_data, int predictions, int lenses, void (*changed)(void));

/**
 * Lenses the camera can run detection on at once (1..VOD_MAX_LENSES).
 * Needs no subscription, so settings can be applied before VOD_Init.
 */
int VOD_Lens_Capacity(void);

/**
 * Lenses with a running subscription, ascending.
 * @return Number of lens numbers written to lenses.
 */
int VOD_Lenses(int *lenses, int max);

cJSON*	VOD_Detector_Information();
cJSON*	VOD_Label_List();
void	VOD_Reset();

/**
 * Shutdown and free all resources.
 */
void VOD_Shutdown(void);

#ifdef __cplusplus
}
#endif

#endif // VOD_H
