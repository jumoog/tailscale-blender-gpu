"""Blender startup script: point Cycles at the NVIDIA GPU (OptiX, falling back to CUDA)."""
import bpy
from bpy.app.handlers import persistent


@persistent
def _use_gpu_in_scenes(*_args):
    for scene in bpy.data.scenes:
        scene.cycles.device = "GPU"


def _setup_devices():
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
    except KeyError:
        print("[gpu_setup] Cycles add-on not loaded", flush=True)
        return None
    for device_type in ("OPTIX", "CUDA"):
        try:
            prefs.compute_device_type = device_type
        except TypeError:
            continue
        prefs.refresh_devices()
        gpus = [d for d in prefs.devices if d.type == device_type]
        if gpus:
            for d in prefs.devices:
                d.use = d.type == device_type
            print(f"[gpu_setup] Cycles uses {device_type}: {[d.name for d in gpus]}", flush=True)
            break
    else:
        print("[gpu_setup] no OptiX/CUDA device found; Cycles stays on CPU", flush=True)
    _use_gpu_in_scenes()
    return None


def register():
    bpy.app.handlers.load_post.append(_use_gpu_in_scenes)
    bpy.app.timers.register(_setup_devices, first_interval=1.0)


def unregister():
    if _use_gpu_in_scenes in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_use_gpu_in_scenes)
