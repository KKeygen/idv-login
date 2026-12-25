/* SPDX-License-Identifier: LGPL-2.1-or-later */
/* DXMT v0.80 ships two 132-entry Unix call tables and v0.81 has 146 entries. Only calls 72/73
 * (CreateMetalViewFromHWND / ReleaseMetalView) require the Wine 11.10
 * window compatibility adapter. Other calls retain their upstream implementation.
 * See DXMT src/winemetal/{winemetal_thunks.h,winemetal_thunks.c,unix/winemetal_unix.c}.
 */
#include <dlfcn.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef CALL_COUNT
#define CALL_COUNT 132
#endif
#if CALL_COUNT != 132 && CALL_COUNT != 146
#error Unsupported DXMT call-table ABI
#endif
#define CREATE_VIEW 72
#define RELEASE_VIEW 73
#define STATUS_SUCCESS 0
#define STATUS_UNSUCCESSFUL ((int32_t)0xc0000001u)

typedef int32_t (*unix_call)(void *);
typedef void *(*create_view_fn)(void *, void *, void **);
typedef void (*release_view_fn)(void *);
struct create_view_args { uint64_t hwnd, device, view, layer; };
struct release_view_args { uint64_t view; };

__attribute__((visibility("default"))) unix_call __wine_unix_call_funcs[CALL_COUNT];
__attribute__((visibility("default"))) unix_call __wine_unix_call_wow64_funcs[CALL_COUNT];

static int sibling_path(char *path, const char *name)
{
    Dl_info info;
    const char *slash;
    size_t dir_len;
    if (!dladdr((void *)sibling_path, &info) || !info.dli_fname) return 0;
    slash = strrchr(info.dli_fname, '/');
    if (!slash) return 0;
    dir_len = (size_t)(slash - info.dli_fname) + 1;
    if (dir_len + strlen(name) >= PATH_MAX) return 0;
    memcpy(path, info.dli_fname, dir_len);
    strcpy(path + dir_len, name);
    return 1;
}

/* The driver is already used by Wine for this HWND. Obtain its own module
 * handle without changing the Wine loader's global symbol visibility. */
static void *driver_handle(void)
{
    char path[PATH_MAX];
    if (!sibling_path(path, "winemac.so")) return NULL;
    return dlopen(path, RTLD_LAZY | RTLD_LOCAL | RTLD_NOLOAD);
}

static int32_t create_view(void *opaque)
{
    struct create_view_args *arg = opaque;
    void *driver, *view, *layer = NULL;
    create_view_fn create;
    arg->view = arg->layer = 0;
    if (!(driver = driver_handle())) return STATUS_UNSUCCESSFUL;
    create = (create_view_fn)dlsym(driver, "dxmt_macdrv_create_view");
    view = create ? create((void *)(uintptr_t)arg->hwnd, (void *)(uintptr_t)arg->device, &layer) : NULL;
    dlclose(driver);
    if (!view || !layer) return STATUS_UNSUCCESSFUL;
    arg->view = (uint64_t)(uintptr_t)view;
    arg->layer = (uint64_t)(uintptr_t)layer;
    return STATUS_SUCCESS;
}

static int32_t release_view(void *opaque)
{
    struct release_view_args *arg = opaque;
    void *driver;
    release_view_fn release;
    if (!arg->view) return STATUS_SUCCESS;
    if (!(driver = driver_handle())) return STATUS_UNSUCCESSFUL;
    release = (release_view_fn)dlsym(driver, "dxmt_macdrv_release_view");
    if (release) release((void *)(uintptr_t)arg->view);
    dlclose(driver);
    return release ? STATUS_SUCCESS : STATUS_UNSUCCESSFUL;
}

__attribute__((constructor)) static void initialise_bridge(void)
{
    char path[PATH_MAX];
    void *backend;
    const unix_call *native, *wow64;
    if (!sibling_path(path, "winemetal-real.so") || !(backend = dlopen(path, RTLD_NOW | RTLD_LOCAL)))
    {
        fprintf(stderr, "DXMT bridge: unable to load the pinned upstream Metal backend\n");
        abort();
    }
    native = dlsym(backend, "__wine_unix_call_funcs");
    wow64 = dlsym(backend, "__wine_unix_call_wow64_funcs");
    if (!native || !wow64 || native == __wine_unix_call_funcs || wow64 == __wine_unix_call_wow64_funcs)
    {
        fprintf(stderr, "DXMT bridge: incompatible DXMT call tables\n");
        abort();
    }
    memcpy(__wine_unix_call_funcs, native, sizeof(__wine_unix_call_funcs));
    memcpy(__wine_unix_call_wow64_funcs, wow64, sizeof(__wine_unix_call_wow64_funcs));
    __wine_unix_call_funcs[CREATE_VIEW] = __wine_unix_call_wow64_funcs[CREATE_VIEW] = create_view;
    __wine_unix_call_funcs[RELEASE_VIEW] = __wine_unix_call_wow64_funcs[RELEASE_VIEW] = release_view;
    /* Keep the backend resident because the table stores its entry points. */
}
