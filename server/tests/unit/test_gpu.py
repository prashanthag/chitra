"""Hardware-acceleration selection (gpu.py) with the ffmpeg probe faked."""
import sys
import types

import pytest

import gpu

ALL_ENCODERS = " V....D h264_nvenc\n V....D h264_qsv\n V....D h264_videotoolbox\n V....D h264_amf\n V....D h264_vaapi\n V....D libx264"
ALL_HWACCELS = "Hardware acceleration methods:\ncuda\nqsv\nvideotoolbox\nvaapi"


@pytest.fixture
def probe(monkeypatch):
    """Control what ffmpeg lists and which backends really encode."""
    state = {"encoders": ALL_ENCODERS, "hwaccels": ALL_HWACCELS, "works": set(gpu._BACKENDS)}
    monkeypatch.setattr(gpu, "_probe", lambda: (state["encoders"], state["hwaccels"]))
    monkeypatch.setattr(gpu, "_works", lambda b: b in state["works"])
    monkeypatch.delenv("GPU_BACKEND", raising=False)
    monkeypatch.delenv("USE_CUDA", raising=False)
    gpu.detect_backend.cache_clear()
    yield state
    gpu.detect_backend.cache_clear()


@pytest.mark.req("REQ-GPU-001")
def test_priority_order_nvidia_first(probe):
    assert gpu.detect_backend() == gpu.NVIDIA


@pytest.mark.req("REQ-GPU-001")
def test_listed_but_broken_encoder_is_skipped(probe):
    probe["works"] = {gpu.QSV, gpu.CPU}
    assert gpu.detect_backend() == gpu.QSV


@pytest.mark.req("REQ-GPU-001")
def test_encoder_without_its_hwaccel_is_skipped(probe):
    probe["hwaccels"] = "qsv\n"
    probe["works"] = {gpu.NVIDIA, gpu.QSV}
    assert gpu.detect_backend() == gpu.QSV


@pytest.mark.req("REQ-GPU-001")
def test_amf_needs_no_hwaccel(probe):
    probe["encoders"] = " h264_amf\n libx264"
    probe["hwaccels"] = ""
    assert gpu.detect_backend() == gpu.AMF


@pytest.mark.req("REQ-GPU-001")
def test_nothing_works_means_cpu(probe):
    probe["works"] = set()
    assert gpu.detect_backend() == gpu.CPU
    gpu.detect_backend.cache_clear()
    probe["encoders"], probe["hwaccels"] = "", ""
    assert gpu.detect_backend() == gpu.CPU


@pytest.mark.req("REQ-GPU-001")
@pytest.mark.parametrize("value, backend", [("nvidia", "nvidia"), ("CPU", "cpu"), (" qsv ", "qsv"),
                                            ("vaapi", "vaapi"), ("bogus", "cpu"), ("auto", "nvidia")])
def test_gpu_backend_env_override(probe, monkeypatch, value, backend):
    monkeypatch.setenv("GPU_BACKEND", value)
    assert gpu.detect_backend() == backend


@pytest.mark.req("REQ-GPU-001")
def test_use_cuda_zero_means_cpu(probe, monkeypatch):
    monkeypatch.setenv("USE_CUDA", "0")
    assert gpu.detect_backend() == gpu.CPU


@pytest.mark.req("REQ-GPU-001")
def test_detection_is_cached(probe):
    assert gpu.detect_backend() == gpu.NVIDIA
    probe["works"] = set()
    assert gpu.detect_backend() == gpu.NVIDIA           # lru_cache: probed once per process


@pytest.mark.req("REQ-GPU-002")
@pytest.mark.parametrize("backend", list(gpu._BACKENDS))
def test_transcode_caps_height_without_upscaling(backend):
    inp, out = gpu.transcode_args(backend)
    vf = out[out.index("-vf") + 1]
    assert "min(1080,ih)" in vf
    assert gpu._BACKENDS[backend]["encoder"] in out
    assert out[out.index("-b:v") + 1] == "4M" and out[out.index("-maxrate") + 1] == "6M"
    assert isinstance(inp, list)


@pytest.mark.req("REQ-GPU-002")
def test_transcode_custom_height_and_nvidia_keeps_frames_on_gpu():
    inp, out = gpu.transcode_args(gpu.NVIDIA, max_height=720)
    assert inp == ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    assert out[out.index("-vf") + 1].startswith("scale_cuda=") and "min(720,ih)" in out[out.index("-vf") + 1]


@pytest.mark.req("REQ-GPU-002")
@pytest.mark.parametrize("backend, option, value", [
    (gpu.CPU, "-preset", "veryfast"), (gpu.AMF, "-quality", "balanced"),
    (gpu.NVIDIA, "-preset", "p3"), (gpu.QSV, "-preset", "medium")])
def test_transcode_encoder_settings_are_exact(backend, option, value):
    # Pinned by mutation testing: ffmpeg reads "8m" as 8 milli, and encoder
    # preset names are matched exactly.
    _, out = gpu.transcode_args(backend)
    assert out[out.index(option) + 1] == value
    assert out[out.index("-bufsize") + 1] == "8M"


@pytest.mark.req("REQ-GPU-002")
def test_vaapi_defaults_to_the_first_render_node(monkeypatch):
    monkeypatch.delenv("VAAPI_DEVICE", raising=False)
    inp, _ = gpu.transcode_args(gpu.VAAPI)
    assert inp[inp.index("-hwaccel_device") + 1] == "/dev/dri/renderD128"


@pytest.mark.req("REQ-GPU-002")
def test_vaapi_uses_the_configured_device(monkeypatch):
    monkeypatch.setenv("VAAPI_DEVICE", "/dev/dri/renderD129")
    inp, _ = gpu.transcode_args(gpu.VAAPI)
    assert inp[inp.index("-hwaccel_device") + 1] == "/dev/dri/renderD129"


@pytest.mark.req("REQ-GPU-002", "REQ-THUMB-003")
@pytest.mark.parametrize("backend, args", [
    (gpu.NVIDIA, ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]), (gpu.QSV, ["-hwaccel", "qsv"]),
    (gpu.VIDEOTOOLBOX, ["-hwaccel", "videotoolbox"]), (gpu.VAAPI, []), (gpu.AMF, []), (gpu.CPU, []),
])
def test_thumb_decode_args(backend, args):
    assert gpu.thumb_decode_args(backend) == args


@pytest.mark.req("REQ-THUMB-003")
def test_thumb_scale_filter():
    assert gpu.thumb_scale_vf(gpu.NVIDIA, 480) == "scale_cuda='min(480,iw)':-2,hwdownload,format=nv12"
    assert gpu.thumb_scale_vf(gpu.CPU, 160) == "scale='min(160,iw)':-2"


@pytest.mark.req("REQ-GPU-001")
def test_drop_vf_and_describe():
    assert gpu._drop_vf(["-a", "1", "-vf", "scale=1", "-b", "2"]) == ["-a", "1", "-b", "2"]
    assert gpu._drop_vf(["-vf"]) == []
    assert gpu.describe(gpu.NVIDIA) == "NVIDIA NVENC (CUDA)" and gpu.describe(gpu.CPU) == "CPU (libx264)"
    assert gpu.describe("mystery") == "mystery"


@pytest.mark.req("REQ-GPU-001")
def test_works_probe_runs_a_real_cpu_encode():
    """The CPU encoder is always present: the probe must say it works."""
    assert gpu._works(gpu.CPU) is True


@pytest.mark.req("REQ-GPU-004")
@pytest.mark.parametrize("cuda, xpu, mps, want", [
    (True, True, True, "cuda"), (False, True, True, "xpu"), (False, False, True, "mps"), (False, False, False, "cpu"),
])
def test_torch_device_preference(cuda, xpu, mps, want):
    t = types.SimpleNamespace(
        cuda=types.SimpleNamespace(is_available=lambda: cuda),
        xpu=types.SimpleNamespace(is_available=lambda: xpu),
        backends=types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: mps)))
    assert gpu.torch_device(t) == want


@pytest.mark.req("REQ-GPU-004")
def test_torch_device_survives_a_broken_torch():
    def boom():
        raise RuntimeError("driver")
    t = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=boom), backends=types.SimpleNamespace())
    assert gpu.torch_device(t) == "cpu"


@pytest.fixture
def fake_ort(monkeypatch):
    state = {"available": ["CPUExecutionProvider"], "works": set()}
    mod = types.SimpleNamespace(get_available_providers=lambda: list(state["available"]))
    monkeypatch.setitem(sys.modules, "onnxruntime", mod)
    monkeypatch.setattr(gpu, "_onnx_works", lambda p: p == "CPUExecutionProvider" or p in state["works"])
    monkeypatch.delenv("FACE_DEVICE", raising=False)
    monkeypatch.delenv("USE_CUDA", raising=False)
    return state


@pytest.mark.req("REQ-GPU-003")
def test_onnx_picks_best_working_provider_and_appends_cpu(fake_ort):
    fake_ort["available"] = ["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
    fake_ort["works"] = {"CUDAExecutionProvider"}            # TensorRT listed but its libraries are missing
    assert gpu.onnx_providers() == (["CUDAExecutionProvider", "CPUExecutionProvider"], 0)
    assert gpu.describe_onnx(["CUDAExecutionProvider", "CPUExecutionProvider"]) == "NVIDIA CUDA"


@pytest.mark.req("REQ-GPU-003")
def test_onnx_cpu_only(fake_ort):
    assert gpu.onnx_providers() == (["CPUExecutionProvider"], -1)
    assert gpu.describe_onnx([]) == "CPU"


@pytest.mark.req("REQ-GPU-003")
@pytest.mark.parametrize("env, want", [
    ({"FACE_DEVICE": "cpu"}, (["CPUExecutionProvider"], -1)),
    ({"USE_CUDA": "0"}, (["CPUExecutionProvider"], -1)),
    ({"FACE_DEVICE": "nvidia"}, (["CUDAExecutionProvider", "CPUExecutionProvider"], 0)),
    ({"FACE_DEVICE": "rocm"}, (["CPUExecutionProvider"], -1)),          # asked for what this build lacks
    ({"FACE_DEVICE": "CUDAExecutionProvider"}, (["CUDAExecutionProvider", "CPUExecutionProvider"], 0)),
])
def test_onnx_face_device_override(fake_ort, monkeypatch, env, want):
    fake_ort["available"] = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    fake_ort["works"] = {"CUDAExecutionProvider"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert gpu.onnx_providers() == want


@pytest.mark.req("REQ-GPU-003")
def test_onnx_missing_module_means_cpu(monkeypatch):
    monkeypatch.setitem(sys.modules, "onnxruntime", None)       # import fails
    monkeypatch.delenv("FACE_DEVICE", raising=False)
    monkeypatch.delenv("USE_CUDA", raising=False)
    assert gpu.onnx_providers() == (["CPUExecutionProvider"], -1)


# The names the startup line and the logs show for each backend (pinned by
# mutation testing: only two of them were checked).
@pytest.mark.req("REQ-GPU-001")
@pytest.mark.parametrize("backend, label", [
    (gpu.NVIDIA, "NVIDIA NVENC (CUDA)"), (gpu.QSV, "Intel Quick Sync (QSV)"),
    (gpu.VIDEOTOOLBOX, "Apple VideoToolbox"), (gpu.AMF, "AMD AMF"), (gpu.VAAPI, "VAAPI"),
    (gpu.CPU, "CPU (libx264)")])
def test_every_video_backend_has_its_name(backend, label):
    assert gpu.describe(backend) == label


@pytest.mark.req("REQ-GPU-003")
@pytest.mark.parametrize("provider, label", [
    ("TensorrtExecutionProvider", "NVIDIA TensorRT"), ("CUDAExecutionProvider", "NVIDIA CUDA"),
    ("ROCMExecutionProvider", "AMD ROCm"), ("MIGraphXExecutionProvider", "AMD MIGraphX"),
    ("DmlExecutionProvider", "DirectML GPU"), ("OpenVINOExecutionProvider", "Intel OpenVINO"),
    ("CoreMLExecutionProvider", "Apple CoreML"), ("CPUExecutionProvider", "CPU")])
def test_every_onnx_provider_has_its_name(provider, label):
    assert gpu.describe_onnx([provider, "CPUExecutionProvider"]) == label
    assert gpu.describe_onnx([]) == "CPU"
