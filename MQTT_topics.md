# DataQ MQTT Topics

All topics are prefixed with the **preTopic** configured in MQTT Settings (e.g. `dataq`).  
Full topic form: `{preTopic}/{topic}/{serial}`

Every payload published via `MQTT_Publish_JSON` automatically receives three extra fields appended by the MQTT layer:

| Field | Type | Description |
|---|---|---|
| `serial` | String | Device serial number |
| `name` | String | Camera name (if configured in MQTT settings) |
| `location` | String | Camera location label (if configured in MQTT settings) |

### Multilens cameras

DataQ runs object detection on every lens the camera can analyse at the same time. Topics are the same for all lenses. The `detections`, `tracker`, `path`, `occupancy`, `geospace` and `image` payloads carry `lens`: the zero-based index of the lens the data came from. The first lens (`camera=1` in VAPIX, "Lens 1" in the web UI) is `"lens": 0`, and lens N is `"lens": N-1`. Single-lens cameras send `"lens": 0`. Coordinates are in the view of that lens. `status` and `event` describe the device and have no `lens`.

On a camera with more than one lens, the object `id` is the camera's track id × 10 + `lens`, so `"571"` is track 57 on `"lens": 1`, the second lens. Ids are then unique across lenses. Single-lens cameras keep the camera's track ids.

Only payloads count from 0. Settings, the `lens?id=N` and `objectdetections?lens=N` endpoints, the status keys (`counter_N`, `humans_N`) and VAPIX number lenses from 1.

---

## connect/{serial}

**Retained:** yes  
**Trigger:** On MQTT broker connect / disconnect

### Connected payload
```jsonc
{
  "connected": true,
  "model": "P3245-V",
  "address": "192.168.1.100",
  "lenses": 1,
  "labels": ["Human", "Car", "Bike", "Bus", "Truck"],
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

`lenses` counts active object detection subscriptions. It can be zero during startup or when detection is unavailable. DataQ updates the retained connection message when the active lenses change.

### Disconnected payload (LWT)
```jsonc
{
  "connected": false,
  "address": "192.168.1.100",
  "serial": "B8A44F7ADD87"
}
```

---

## status/{serial}

**Retained:** no  
**Trigger:** Every 15 minutes and once on connect  
**Enable/disable:** `publish.status`

```jsonc
{
  "model": "P3245-V",
  "Network_Kbps": 1024,
  "CPU_average": 42,
  "Uptime_Hours": 72,
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

---

## detections/{serial}

**Retained:** no  
**Trigger:** Every detection cycle (~10 Hz) of each lens, with that lens's objects. An empty `list` is published once when a lens's scene clears.  
**Enable/disable:** `publish.detections`

```jsonc
{
  "lens": 0,
  "list": [
    {
      "id": "abc123",
      "class": "Human",
      "confidence": 87,
      "maxConfidence": 92,
      "x": 412, "y": 530, "w": 80, "h": 200,
      "age": 3.2,
      "idle": 0.0,
      "active": true,
      "timestamp": 1772276400318
    }
  ],
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

| Field | Type | Description |
|---|---|---|
| `lens` | Integer | Lens of every object in `list` (top level), from 0 |
| `id` | String | Unique tracking ID |
| `class` | String | Detected class label |
| `confidence` | Integer | Confidence 0–100 of the last accepted detection |
| `maxConfidence` | Integer | Highest confidence of a frame that passed the scene filter, as in `tracker/{serial}`. A consumer applying the scene threshold checks this field rather than `confidence` |
| `x`, `y` | Integer | Top-left corner in [0,1000] view space |
| `w`, `h` | Integer | Width and height in [0,1000] view space |
| `age` | Float | Seconds the object has been tracked |
| `idle` | Float | Seconds since last significant movement |
| `active` | Boolean | True while tracked, false on delete |
| `timestamp` | Float | Epoch milliseconds of the last observation; it stays unchanged on repeats while the camera lists the object without a detection DataQ accepts, and on the final message |

---

## tracker/{serial}

**Retained:** no  
**Trigger:** At birth and on every significant movement, with that frame's position, and about every 1.5 s while the object stands still. Final message has `active: false`. With scene `maxIdle`, an object idle for longer also gets `active: false`, and when it moves again it is born again: new `birth`, `bx`/`by`, `age` and `distance`.  
**Enable/disable:** `publish.tracker`

With scene `maxStill` (seconds, 0 = off), an object is published from the first time its bounding box moves, and gets `active: false` once the box has been still for longer than that. Any new box movement is a new birth on the same ID, if that frame passes the scene filter or the movement is significant. The box moves when one of its sides is more than `stillThreshold` (in [0,1000] units, default 2) from where it was at the last movement. Boxes of detections that pass the scene filter are only compared with each other, and so are those of rejected ones, as a rejected box can be off; a movement in one kind starts the other over. An object stays hidden until a detection of it has passed the filter, and starts from that one. Time in which the camera lists the object without a detection DataQ accepts does not make it still: it is hidden at the next accepted detection, if the box has not moved. With Tracker Predictions on, predicted boxes are accepted detections. Much smaller movements count than for `idle`, which keeps its own meaning: it goes on through such a birth, so it can be longer than `age`, and an object that has also been idle for longer than `maxIdle` stays hidden until a significant movement. After such a birth, a movement is significant when it leads 50 units away from the birth position or from the last significant movement before it. If that is less than 10 units from the birth position, only `idle` starts over, without a message of its own. The same objects are left out of `detections/{serial}`, occupancy and geospace. For anomaly detection, being hidden is not an exit and coming back is not an entry, also when the track ends while the object is hidden. The entry position is the first one that passed the filter, and the direction is the one from there. The idle and age limits, and occupancy's minimum age, count from the new birth.

A change to an ignored class sends one `active: false` update with the last visible class and position. If the class becomes visible again, a new segment starts on the same ID. Each segment starts with zero speed, peak speed and direction changes, and retains the ID's `maxConfidence`.

```jsonc
{
  "id": "abc123",
  "lens": 0,
  "class": "Human",
  "confidence": 87,
  "maxConfidence": 92,
  "x": 412, "y": 530, "w": 80, "h": 200,
  "cx": 452, "cy": 630,
  "age": 3.2,
  "idle": 0.0,
  "distance": 12.5,
  "dx": 45, "dy": -20,
  "bx": 300, "by": 650,
  "bbx": 260, "bby": 550, "bbw": 80, "bbh": 200,
  "active": true,
  "timestamp": 1772276400318,
  "birth": 1772276397000,
  "color": "Blue",
  "color2": "White",
  "face": false,
  "hat": "None",
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

| Field | Type | Description |
|---|---|---|
| `id` | String | Unique tracking ID |
| `lens` | Integer | Lens the object is seen by, from 0 |
| `class` | String | Detected class label |
| `confidence` | Integer | Confidence 0–100 of the last accepted detection |
| `maxConfidence` | Integer | Highest confidence of a frame that passed the scene’s confidence, area, size and class filters. The class filter uses the published label, including vehicle subtypes such as Car and Truck. Consumers can apply a confidence threshold to this field even when the object’s latest score has dropped. The peak survives a wake from `maxIdle` and a cut-off rebirth |
| `x`, `y`, `w`, `h` | Integer | Bounding box in [0,1000] view space |
| `cx`, `cy` | Integer | Center-of-gravity, per the scene `cog` setting: box center, bottom-center, or estimated feet (Ceiling / Fisheye (feet)) |
| `age` | Float | Total seconds in scene |
| `idle` | Float | Seconds since last significant movement |
| `distance` | Float | Percent of 2D view traversed |
| `dx`, `dy` | Integer | Net displacement from birth position (right/down = positive) |
| `bx`, `by` | Integer | Birth position in [0,1000] |
| `bbx`, `bby`, `bbw`, `bbh` | Integer | Bounding box snapshot at birth (matches `bx`/`by`); used for the first `path` point's `box` |
| `active` | Boolean | False on final delete message |
| `timestamp` | Float | Epoch milliseconds of the last observation; it stays unchanged on repeats while the camera lists the object without a detection DataQ accepts, and on the final message |
| `birth` | Float | Epoch milliseconds when first detected |
| `color` | String | Primary color label _(optional)_ |
| `color2` | String | Secondary color label _(optional)_ |
| `face` | Boolean | Face visible _(optional, humans only)_ |
| `hat` | String | Hat type _(optional, humans only)_ |
| `anomaly` | String | Anomaly reason _(optional)_ |

---

## path/{serial}

**Retained:** no  
**Trigger:** When a tracked object leaves the scene, idles for longer than the scene `maxIdle` or is still for longer than `maxStill` (moving again starts a new path), if it has ≥ 3 sampled positions.  
**Enable/disable:** `publish.path`

A change to an ignored class also ends the current path. If tracking resumes, the next path begins at the first visible position after the gap.

```jsonc
{
  "class": "Car",
  "confidence": 91,
  "age": 8.4,
  "distance": 34.7,
  "dx": 312, "dy": 18,
  "bx": 120, "by": 720,
  "timestamp": 1772276395000,
  "dwell": 1.2,
  "maxSpeed": 4.1,
  "maxIdle": 0.5,
  "id": "abc123",
  "lens": 0,
  "color": "Silver",
  "stitched": true,
  "anomaly": "Wrong way",
  "path": [
    { "x": 120, "y": 720, "d": 0.0, "box": { "x": 80,  "y": 620, "w": 80, "h": 200 } },
    { "x": 210, "y": 715, "d": 0.3, "box": { "x": 170, "y": 615, "w": 80, "h": 200 } },
    { "x": 432, "y": 718, "d": 0.0, "box": { "x": 392, "y": 618, "w": 80, "h": 200 }, "lat": 55.6034, "lon": 13.0021 }
  ],
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

| Field | Type | Description |
|---|---|---|
| `class` | String | Detected class label |
| `confidence` | Integer | The tracker’s `maxConfidence`, which may come from an earlier class. A stitched path carries the higher of its segments’ peaks. With Allow Class Switch enabled, each segment is scored for its final class using observations since its last class change, including frames before the first movement and while stationary. The label with the higher score is published |
| `age` | Float | Total seconds in scene |
| `distance` | Float | Percent of 2D view traversed (can exceed 100) |
| `dx`, `dy` | Integer | Net x/y displacement (right/down = positive) |
| `bx`, `by` | Integer | Birth position in [0,1000] |
| `timestamp` | Float | Epoch milliseconds at birth |
| `dwell` | Float | Max seconds at any single sample point |
| `maxSpeed` | Float | Highest speed detected |
| `maxIdle` | Float | Longest idle period in seconds |
| `id` | String | Unique tracking ID |
| `lens` | Integer | Lens the path was seen by, from 0. Paths are only stitched to paths of the same lens |
| `color`, `color2` | String | Primary/secondary color labels _(optional)_ |
| `face` | Boolean | Face visible _(optional, humans only)_ |
| `hat` | String | Hat type _(optional, humans only)_ |
| `anomaly` | String | Anomaly reason _(optional)_ |
| `stitched` | Boolean | `true` if merged from multiple segments — **only present when stitched**, omitted otherwise |
| `path[].x`, `.y` | Integer | Sample COG position in [0,1000] |
| `path[].d` | Float | Seconds dwelled at this position |
| `path[].box.x`, `.y` | Integer | Bounding box top-left in [0,1000] |
| `path[].box.w`, `.h` | Integer | Bounding box width/height in [0,1000] |
| `path[].lat`, `.lon` | Float | Geographic coordinates _(optional, requires Geospace)_ |

---

## occupancy/{serial}

Whole-frame fallback — published for each lens that has **no polygon areas configured**, with that lens's whole view.

**Retained:** no  
**Trigger:** On change (hold-down debounce: increases immediately, decreases after `holdTime` seconds).  
**Enable/disable:** `publish.occupancy`

```jsonc
{
  "occupancy": {
    "Human": 3,
    "Car": 1
  },
  "lens": 0,
  "timestamp": 1772276400318,
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

`occupancy` is a dynamic object keyed by class name. Classes with count zero are omitted.

---

## occupancy/{serial}/{area_name}

Per-area topic — published for **each configured polygon area** instead of the whole-frame topic above. An area is drawn on one lens and counts only that lens's objects; areas saved before multilens support belong to lens 1.

**Retained:** no  
**Trigger:** On change (hold-down debounce: increases immediately, decreases after `holdTime` seconds).  
**Enable/disable:** `publish.occupancy`

```jsonc
{
  "occupancy": {
    "Human": 2,
    "Car": 0
  },
  "area": "Entrance",
  "lens": 0,
  "timestamp": 1772276400318,
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

`occupancy` contains all class labels that have been counted at least once in this area (zero values are included once a class has appeared). `area` is the user-defined name of the polygon zone, and `lens` the lens it was drawn on, from 0 (the area's `lens` in the occupancy settings counts from 1).

---

## event/{serial}/{eventTopic}

**Retained:** no  
**Trigger:** On subscribed camera event  
**Enable/disable:** `publish.events`

`{eventTopic}` mirrors the Axis event topic suffix (e.g. `acap/DataQ/anomaly`, `VideoSource/DayNightVision`).

```jsonc
{
  "timestamp": 1772276400318,
  "active": true,
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

Additional fields are event-specific and come from the Axis event system.

---

## geospace/{serial}

**Retained:** no  
**Trigger:** Every tracker update of a lens whose Geospace calibration is active. Each lens is calibrated on its own.  
**Enable/disable:** `publish.geospace`

```jsonc
{
  "class": "Human",
  "lat": 55.603421,
  "lon": 13.002187,
  "age": 3.2,
  "idle": 0.0,
  "id": "abc123",
  "lens": 0,
  "active": true,
  "confidence": 87,
  "maxConfidence": 92,
  "distance": 12.5,
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

---

## image/{serial}

**Retained:** no  
**Trigger:** Immediately when enabled; then daily at 12:00 local time. One image per lens.  
**Enable/disable:** `publish.image`

Resolution: **640×360** for 16:9 lenses. For other aspect ratios the smallest supported resolution with width ≥ 640 is used.

```jsonc
{
  "lens": 0,
  "rotation": 0,
  "aspect": "16:9",
  "timestamp": 1772276400318,
  "image": "<base64-encoded JPEG>",
  "serial": "B8A44F7ADD87",
  "name": "Front entrance",
  "location": "Sweden"
}
```

| Field | Type | Description |
|---|---|---|
| `lens` | Integer | Lens the image is from, from 0 |
| `rotation` | Integer | Rotation in degrees (0, 90, 180, 270) set in the lens's scene |
| `aspect` | String | The lens's aspect ratio (e.g. `16:9`, `4:3`) |
| `timestamp` | Float | Epoch milliseconds of capture |
| `image` | String | Base64-encoded JPEG |
