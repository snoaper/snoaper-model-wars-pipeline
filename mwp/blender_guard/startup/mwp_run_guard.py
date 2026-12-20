"""Model Wars Pipeline run guard: keeps Blender's renders inside the run sandbox from crashing.

The sandbox gives a run no window server and no GPU. Eevee, Workbench, Cycles on the GPU, Grease Pencil and Freestyle
each need one of them, and Blender aborts when it is refused. So inside a run every render uses Cycles on the CPU:
just before each render starts, this switches every scene over, and prints each change so the run's log shows it.

Blender loads this at start-up because the run's environment names its folder in BLENDER_SYSTEM_SCRIPTS.
"""
import bpy
from bpy.app.handlers import persistent

NEEDS_GPU = {"BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH"}
GREASE_PENCIL = {"GREASEPENCIL", "GPENCIL"}
_said = set()


def _say(text):
    if text not in _said:
        _said.add(text)
        print(f"Model Wars sandbox: {text}", flush=True)


def _cpu_devices_only():
    """Cycles lists only the CPU, so it never reaches for Metal."""
    try:
        import _cycles
    except ImportError:
        return
    real = _cycles.available_devices
    if getattr(real, "__name__", "") == "mwp_cpu_only":
        return

    def mwp_cpu_only(device_type="CPU", *args, **kwargs):
        return real("CPU", *args, **kwargs)

    _cycles.available_devices = mwp_cpu_only


def _no_gpu_init():
    """gpu.init() would start the GPU, which a run can't reach, so it raises a plain error instead."""
    try:
        import gpu
    except ImportError:
        return
    if getattr(getattr(gpu, "init", None), "__name__", "") == "mwp_no_gpu":
        return

    def mwp_no_gpu(*_args, **_kwargs):
        raise RuntimeError("Model Wars sandbox: there is no GPU here, so the gpu module can't draw. "
                           "Render with Cycles on the CPU instead.")

    gpu.init = mwp_no_gpu


def fix_scene(scene):
    r = scene.render
    if r.engine in NEEDS_GPU:
        _say(f"{r.engine} needs a GPU, which runs here don't have, so scene '{scene.name}' renders with Cycles on "
             "the CPU.")
        r.engine = "CYCLES"
    if r.engine == "CYCLES":
        c = scene.cycles
        if c.device != "CPU":
            _say("Cycles renders on the CPU here: runs have no GPU.")
            c.device = "CPU"
        if getattr(c, "denoising_use_gpu", False):
            c.denoising_use_gpu = False
    if getattr(r, "compositor_device", "CPU") != "CPU":
        _say("The compositor runs on the CPU here: runs have no GPU.")
        r.compositor_device = "CPU"
    if getattr(r, "use_freestyle", False):
        _say("Freestyle lines need a GPU, which runs here don't have, so they're switched off.")
        r.use_freestyle = False
    for ob in scene.objects:
        if ob.type in GREASE_PENCIL and not ob.hide_render:
            _say("Grease Pencil objects need a GPU to render, which runs here don't have, so they're left out of "
                 "the render.")
            ob.hide_render = True


@persistent
def before_render(*_args):
    addon = bpy.context.preferences.addons.get("cycles")
    if addon is not None:
        try:
            addon.preferences.compute_device_type = "NONE"
        except (TypeError, AttributeError):
            pass
    for scene in bpy.data.scenes:
        fix_scene(scene)


def register():
    _cpu_devices_only()
    _no_gpu_init()
    for handlers in (bpy.app.handlers.render_init, bpy.app.handlers.load_post):
        if before_render not in handlers:
            handlers.append(before_render)


def unregister():
    for handlers in (bpy.app.handlers.render_init, bpy.app.handlers.load_post):
        if before_render in handlers:
            handlers.remove(before_render)
