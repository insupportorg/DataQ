#ifndef STITCH_H
#define STITCH_H

#include <stdbool.h>
#include <stddef.h>
#include "cJSON.h"

typedef void (*stitch_callback)(cJSON*);

int  Stitch_Init(stitch_callback cb);
int  Stitch_Settings(int lens, cJSON* settings);   // Each lens has its own stitch area. Any thread; applied on the main loop
void Stitch_Path(cJSON* path);                     // Matches only paths of the same "lens"

#ifdef __cplusplus
}
#endif

#endif // VOD_H