// Linux x86_64, System V ABI. See native_backend.py for the matching ctypes layout.
// Player pointers are looked up afresh on the primary thread, never retained.
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <pthread.h>

#define EXPORT extern "C" __attribute__((visibility("default")))

namespace {
struct Vec2 { float width, height; };
struct Vec3 { float x, y, z; };
struct Box { Vec3 min, max; };
struct Readback {
    Box box;
    Vec2 dimensions;
    uint64_t runtime_id;
    uint32_t riding, sneaking, crawling, swimming, gliding, sleeping;
};
struct Functions {
    void *(*server)();
    int (*protocol)(const void *);
    bool (*primary)(const void *);
    void *(*level)(const void *);
    void *(*handle)(const void *);
    const Box *(*box)(const void *);
    const Vec2 *(*dimensions)(const void *);
    bool (*player)(const void *);
    bool (*removed)(const void *);
    uint64_t (*runtime_id)(const void *);
    void (*set_box)(void *, const Box *);
    void (*queue_update)(void *, const Vec2 *);
    const Vec3 *(*position)(const void *);
    bool (*riding)(const void *);
    bool (*sneaking)(const void *);
    bool (*flag)(const void *, int);
};
struct Bindings {
    Functions fn;
    int protocol;
    int lookup_slot;
};
static_assert(sizeof(void *) == 8 && sizeof(Functions) == 128 && sizeof(Bindings) == 136);
static_assert(sizeof(Box) == 24 && sizeof(Readback) == 64);
using PlayerLookup = void *(*)(const void *, uint64_t);
constexpr int CRAWLING = 114, SWIMMING = 57, GLIDING = 32, SLEEPING = 76;

Bindings binding{};
pthread_t owner{};
bool bound = false;
thread_local const char *error = "";
int fail(const char *why) { error = why; return 1; }

// Index the current process mappings at bind time. Refresh on a miss for
// worlds, chunks or actors allocated after startup. Never change permissions.
struct Range { uintptr_t lo, hi; bool read, write, exec; };
Range ranges[16384];
size_t count = 0;
bool read_maps() {
    count = 0;
    FILE *file = std::fopen("/proc/self/maps", "r");
    if (!file) return false;
    char line[4096], access[5];
    unsigned long lo, hi;
    while (std::fgets(line, sizeof(line), file)) {
        if (std::sscanf(line, "%lx-%lx %4s", &lo, &hi, access) != 3) continue;
        if (count == sizeof(ranges) / sizeof(Range) || (count && ranges[count-1].hi > lo)) {
            count = 0;
            break;
        }
        ranges[count++] = {lo, hi, access[0]=='r', access[1]=='w', access[2]=='x'};
    }
    std::fclose(file);
    return count != 0;
}
bool mapped(const void *p, size_t bytes, char permission = 'r') {
    uintptr_t address = reinterpret_cast<uintptr_t>(p);
    if (!p || !bytes) return false;
    for (int attempt=0; attempt<2; ++attempt) {
        if (attempt && !read_maps()) return false;
        size_t a = 0, b = count;
        while (a < b) {
            size_t mid = a + (b-a)/2;
            const auto &r = ranges[mid];
            if (address < r.lo) b = mid;
            else if (address >= r.hi) a = mid+1;
            else {
                if (bytes <= r.hi-address && (permission=='x' ? r.exec : permission=='w' ? r.write : r.read))
                    return true;
                break;
            }
        }
    }
    return false;
}

bool supported(const Bindings &b) {
    // Linux ILevel has two destructor entries. 26.71 inserted getRuntimeStrictEntity.
    return (b.protocol == 2259 && b.lookup_slot == 76)
        || ((b.protocol == 2169 || b.protocol == 2193) && b.lookup_slot == 75);
}
bool finite(Vec3 p) { return std::isfinite(p.x) && std::isfinite(p.y) && std::isfinite(p.z); }
bool valid(Vec2 d) {
    return d.width >= 0.05f && d.width <= 32.f && d.height >= 0.05f && d.height <= 32.f;
}
bool near(float a, float b, float tolerance = 0.02f) { return std::fabs(a-b) < tolerance; }
bool anchored(const Box &box, Vec3 feet) {
    return finite(box.min) && finite(box.max)
        && box.min.x < box.max.x && box.min.y < box.max.y && box.min.z < box.max.z
        && near((box.min.x+box.max.x)*0.5f, feet.x, 0.1f)
        && near((box.min.z+box.max.z)*0.5f, feet.z, 0.1f)
        && near(box.min.y, feet.y, 0.25f);
}

int lookup(uint64_t id, const Vec3 *feet, void *&actor) {
    if (!bound || !pthread_equal(pthread_self(), owner)) return fail("Native call outside the server thread.");
    if (!id || !feet || !finite(*feet) || std::fabs(feet->x)>100000 || std::fabs(feet->z)>100000)
        return fail("Player coordinates must be finite and within 100000 blocks of X/Z zero.");
    const auto &f = binding.fn;
    auto server = f.server();
    if (!server || !f.primary(server) || f.protocol(server) != binding.protocol)
        return fail("Endstone thread or protocol changed.");
    auto level = f.level(server);
    if (!mapped(level, sizeof(void *))) return fail("No loaded Endstone level.");
    auto handle = f.handle(level);
    if (!mapped(handle, sizeof(void *))) return fail("No valid level handle.");
    void **table;
    std::memcpy(&table, handle, sizeof(table));
    if (!mapped(table, (binding.lookup_slot+1)*sizeof(void *)) || !mapped(table[binding.lookup_slot], 1, 'x'))
        return fail("Cannot verify the runtime player lookup.");
    auto get_player = reinterpret_cast<PlayerLookup>(table[binding.lookup_slot]);
    actor = get_player(handle, id);
    if (!mapped(actor, sizeof(void *))) return fail("Player runtime ID is no longer present.");
    if (!f.player(actor) || f.removed(actor) || f.runtime_id(actor) != id)
        return fail("Native target is not the requested live player.");
    return 0;
}

int read_body(void *actor, uint64_t id, Vec3 feet, Readback *out) {
    const auto &f = binding.fn;
    const auto *box = f.box(actor);
    const auto *dim = f.dimensions(actor);
    const auto *position = f.position(actor);
    if (!out || !mapped(box, sizeof(Box)) || !mapped(dim, sizeof(Vec2)) || !mapped(position, sizeof(Vec3)))
        return fail("Cannot read player dimensions.");
    if (!valid(*dim) || !anchored(*box, feet) || !finite(*position)
        || !near(position->x, feet.x, 0.1f) || !near(position->z, feet.z, 0.1f))
        return fail("Native body does not match the player's position. Stand still and try again.");
    *out = {*box, *dim, id, f.riding(actor), f.sneaking(actor), f.flag(actor, CRAWLING),
            f.flag(actor, SWIMMING), f.flag(actor, GLIDING), f.flag(actor, SLEEPING)};
    return 0;
}
} // namespace

EXPORT unsigned ns_abi_version() { return 3; }
EXPORT const char *ns_error() { return error; }

EXPORT int ns_bind(const Bindings *input) try {
    if (!input || !supported(*input)) return fail("Unsupported Endstone collision profile.");
    if (bound && (!pthread_equal(pthread_self(), owner) || binding.protocol != input->protocol))
        return fail("Cannot switch the live collision profile or thread.");
    if (!read_maps()) return fail("Cannot read the server's memory mappings.");
    const void *addresses[16];
    std::memcpy(addresses, &input->fn, sizeof(addresses));
    for (auto p : addresses)
        if (!mapped(p, 1, 'x')) return fail("A required Endstone function is not executable.");
    auto server = input->fn.server();
    if (!server || !input->fn.primary(server) || input->fn.protocol(server) != input->protocol)
        return fail("Endstone thread or protocol check failed.");
    binding = *input;
    owner = pthread_self();
    bound = true;
    return 0;
} catch (...) { return fail("Endstone error while binding the collision library."); }

EXPORT int ns_inspect(uint64_t id, const Vec3 *feet, Readback *out) try {
    void *actor;
    if (lookup(id, feet, actor)) return 1;
    return read_body(actor, id, *feet, out);
} catch (...) { return fail("Endstone error reading the player body."); }

EXPORT int ns_resize(uint64_t id, const Vec3 *feet, float width, float height, int queue, Readback *out) try {
    const Vec2 desired{width, height};
    if (!out || !valid(desired) || (queue != 0 && queue != 1)) return fail("Invalid body dimensions.");
    void *actor;
    Readback before;
    if (lookup(id, feet, actor) || read_body(actor, id, *feet, &before)) return 1;
    const auto &f = binding.fn;
    const auto &b = before.box;
    const float x = (b.min.x+b.max.x)*0.5f, y = b.min.y, z = (b.min.z+b.max.z)*0.5f;
    const Box next{{x-width/2, y, z-width/2}, {x+width/2, y+height, z+width/2}};
    if (!anchored(next, *feet)) return fail("Proposed body would move the player's feet.");
    // Both references point into the actor's AABBShapeComponent. Endstone
    // provides a setter for its AABB and only a const accessor for bb_dim.
    auto *dims = const_cast<Vec2 *>(f.dimensions(actor));
    if (!mapped(dims, sizeof(*dims), 'w') || !mapped(f.box(actor), sizeof(Box), 'w'))
        return fail("Player body is not writable.");
    *dims = desired;
    f.set_box(actor, &next);
    if (queue) f.queue_update(actor, &desired);
    if (read_body(actor, id, *feet, out)) return 1;
    const auto &actual = out->box;
    if (!near(out->dimensions.width, width) || !near(out->dimensions.height, height)
        || !near(actual.max.x-actual.min.x, width) || !near(actual.max.z-actual.min.z, width)
        || !near(actual.max.y-actual.min.y, height) || !near(actual.min.y, y))
        return fail("Server did not retain the requested dimensions.");
    return 0;
} catch (...) { return fail("Endstone error resizing the player body."); }
