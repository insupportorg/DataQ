"""Run isolated production C functions with a host C compiler.

Requires Python 3 and cc/gcc/clang, or cl in a Visual Studio developer shell.
The camera SDK is not needed; hardware interfaces are supplied by each harness.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
# Braces, plus the literals and comments whose braces must not be counted
TOKEN = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*.*?\*/|[{}]', re.S)


def function(source, signature):
    # A definition reaches its "{" before any ";", which skips prototypes
    definition = re.search(re.escape(signature) + r"[^;{]*\{", source)
    depth, end = 1, definition.end()
    while depth:
        token = TOKEN.search(source, end)
        depth += (token.group() == "{") - (token.group() == "}")
        end = token.end()
    return source[definition.start():end]


_LENS = (APP / "Lens.c").read_text(encoding="utf-8-sig")
# Lens.c's conversion between lens numbers (from 1) and the "lens" of payloads (from 0),
# for code that writes or reads a payload's lens. Include cJSON.h before it.
LENS_PAYLOAD = "\n".join(function(_LENS, signature) for signature in (
    "void Lens_Add_To_Payload(", "int Lens_Of_Payload(",
)) + "\n"


def run(code, sources=()):
    compiler = next((shutil.which(name) for name in ("cc", "gcc", "clang", "cl")
                     if shutil.which(name)), None)
    if not compiler:
        raise SystemExit("A host C compiler is required (cc/gcc/clang or a Visual Studio developer shell).")
    with tempfile.TemporaryDirectory(prefix="dataq-test-") as directory:
        directory = Path(directory)
        harness = directory / "harness.c"
        harness.write_text(code, encoding="utf-8")
        executable = directory / "harness.exe"
        inputs = [str(harness), *(str(APP / name) for name in sources)]
        if Path(compiler).stem.lower() == "cl":
            command = [compiler, "/nologo", "/D_CRT_SECURE_NO_WARNINGS", "/I" + str(APP),
                       *inputs, "/Fe:" + str(executable)]
        else:
            command = [compiler, "-std=gnu11", "-I", str(APP), *inputs, "-lm", "-o", str(executable)]
        subprocess.run(command, cwd=directory, check=True)
        subprocess.run([str(executable)], cwd=directory, check=True)


# Minimal single-threaded GLib for harnesses: a list-backed hash table, lists, a queue,
# a mutex that must pair up, and a main context that runs invoked functions at once.
# Define CHECK(condition) before it.
GLIB_STUBS = r'''
typedef int gboolean;
typedef void* gpointer;
typedef const void* gconstpointer;
typedef int gint;
typedef unsigned int guint;
#define TRUE 1
#define FALSE 0
typedef guint (*GHashFunc)(gconstpointer);
typedef gboolean (*GEqualFunc)(gconstpointer, gconstpointer);
typedef void (*GDestroyNotify)(gpointer);
typedef gboolean (*GSourceFunc)(gpointer);
#define G_SOURCE_REMOVE 0
#define G_SOURCE_CONTINUE 1
typedef struct HashNode { void *key, *value; struct HashNode *next; } HashNode;
typedef struct { HashNode *head; GEqualFunc equal; GDestroyNotify free_key, free_value; } GHashTable;
typedef struct { GHashTable *table; HashNode *current, *next; } GHashTableIter;
static guint g_str_hash(gconstpointer key) { (void)key; return 0; }
static gboolean g_str_equal(gconstpointer a, gconstpointer b) { return strcmp(a, b) == 0; }
static GHashTable* g_hash_table_new_full(GHashFunc hash, GEqualFunc equal, GDestroyNotify free_key, GDestroyNotify free_value) {
    (void)hash;
    GHashTable *table = calloc(1, sizeof(GHashTable));
    table->equal = equal; table->free_key = free_key; table->free_value = free_value;
    return table;
}
static void free_node(GHashTable *table, HashNode *node) {
    if (table->free_key) table->free_key(node->key);
    if (table->free_value) table->free_value(node->value);
    free(node);
}
static void unlink_node(GHashTable *table, HashNode *node) {
    HashNode **link = &table->head;
    while (*link != node) link = &(*link)->next;
    *link = node->next;
}
static gpointer g_hash_table_lookup(GHashTable *table, gconstpointer key) {
    for (HashNode *node = table->head; node; node = node->next)
        if (table->equal(node->key, key)) return node->value;
    return NULL;
}
static gboolean g_hash_table_insert(GHashTable *table, gpointer key, gpointer value) {
    HashNode *node = calloc(1, sizeof(HashNode));
    node->key = key; node->value = value; node->next = table->head;
    table->head = node;
    return TRUE;
}
static gboolean g_hash_table_remove(GHashTable *table, gconstpointer key) {
    for (HashNode *node = table->head; node; node = node->next) {
        if (table->equal(node->key, key)) { unlink_node(table, node); free_node(table, node); return TRUE; }
    }
    return FALSE;
}
static void g_hash_table_destroy(GHashTable *table) {
    while (table->head) { HashNode *node = table->head; table->head = node->next; free_node(table, node); }
    free(table);
}
static void g_hash_table_iter_init(GHashTableIter *iter, GHashTable *table) {
    iter->table = table; iter->current = NULL; iter->next = table->head;
}
static gboolean g_hash_table_iter_next(GHashTableIter *iter, gpointer *key, gpointer *value) {
    if (!iter->next) return FALSE;
    iter->current = iter->next; iter->next = iter->current->next;
    if (key) *key = iter->current->key;
    if (value) *value = iter->current->value;
    return TRUE;
}
static void g_hash_table_iter_remove(GHashTableIter *iter) {
    unlink_node(iter->table, iter->current); free_node(iter->table, iter->current); iter->current = NULL;
}
typedef struct _GList { void *data; struct _GList *next, *prev; } GList;
static GList* g_list_prepend(GList *list, void *data) {
    GList *node = calloc(1, sizeof(GList));
    node->data = data; node->next = list;
    if (list) list->prev = node;
    return node;
}
static GList* g_list_append(GList *list, void *data) {
    GList *node = calloc(1, sizeof(GList)), *last = list;
    node->data = data;
    if (!list) return node;
    while (last->next) last = last->next;
    last->next = node; node->prev = last;
    return list;
}
static GList* g_list_delete_link(GList *list, GList *link) {
    if (link->prev) link->prev->next = link->next; else list = link->next;
    if (link->next) link->next->prev = link->prev;
    free(link);
    return list;
}
static GList* g_list_remove(GList *list, const void *data) {
    for (GList *node = list; node; node = node->next)
        if (node->data == data) return g_list_delete_link(list, node);
    return list;
}
static GList* g_list_reverse(GList *list) {
    GList *last = NULL;
    while (list) { last = list; list = last->next; last->next = last->prev; last->prev = list; }
    return last;
}
static unsigned g_list_length(GList *list) { unsigned n = 0; for (; list; list = list->next) n++; return n; }
static void g_list_free(GList *list) { while (list) { GList *next = list->next; free(list); list = next; } }
typedef struct { GList *head, *tail; unsigned length; } GQueue;
#define G_QUEUE_INIT { NULL, NULL, 0 }
static void g_queue_push_tail(GQueue *q, void *data) {
    GList *node = calloc(1, sizeof(GList));
    node->data = data; node->prev = q->tail;
    if (q->tail) q->tail->next = node; else q->head = node;
    q->tail = node; q->length++;
}
static void* g_queue_pop_head(GQueue *q) {
    GList *node = q->head;
    if (!node) return NULL;
    void *data = node->data;
    q->head = node->next;
    if (q->head) q->head->prev = NULL; else q->tail = NULL;
    q->length--; free(node);
    return data;
}
typedef struct { int locked; } GMutex;
static void g_mutex_lock(GMutex *m) { CHECK(!m->locked); m->locked = 1; }
static void g_mutex_unlock(GMutex *m) { CHECK(m->locked); m->locked = 0; }
static void g_main_context_invoke(void *context, GSourceFunc function, gpointer data) { (void)context; function(data); }
'''
