#!/usr/bin/env python3
"""
harness.hardware.probe: Multi-tier GPU/CPU probing, device filtering, and model sizing.

Detection Cascade:
  Tier 1: PyTorch / CUDA runtime (torch.cuda)
  Tier 2: nvidia-smi CLI query
  Tier 3: /proc/driver/nvidia/gpus/*/information and /sys/bus/pci/devices/* sysfs

Rules:
  - Exclude non-nvidia drivers (e.g. vfio-pci VM passthrough)
  - Exclude compute capability < 8.0 (e.g. Pascal CC 6.1)
  - Homogeneous multi-GPU: tensor_parallel_size = count, effective VRAM = count * VRAM
  - Heterogeneous multi-GPU: select primary with largest VRAM and highest CC; set CUDA_VISIBLE_DEVICES
  - Total VRAM >= 30GB: Model ornith-1.5-35b, ctx 262144, static mem 0.88 (or 0.92 for >=100GB), cpu_offload: false
  - 20-30GB VRAM:
      Pure GPU: ctx 65536, cpu_offload: false
      Target ctx >= 256k AND RAM >= 32GB: ctx 262144, cpu_offload: true, cpu_offload_gb: 8
  - 14-20GB VRAM: Model ornith-1.5-9b, ctx 262144, static mem 0.88, cpu_offload: false
  - 8-14GB VRAM: Model ornith-1.5-9b, ctx 32768-65536, static mem 0.85, cpu_offload: false
  - Guarded CPU offload: NEVER enabled if GPU VRAM can hold target context.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, asdict, field
import json
import math
import os
import re
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class GPUInfo:
    index: int
    name: str
    memory_total_mb: int
    memory_free_mb: Optional[int] = None
    compute_cap: float = 0.0
    driver: str = "nvidia"
    driver_version: str = "unknown"
    pci_bus_id: str = "unknown"


@dataclass
class SystemResources:
    cpu_model: str = "unknown"
    cpu_cores: int = 1
    ram_total_mb: int = 0
    ram_available_mb: int = 0


@dataclass
class ProbedProfile:
    profile: str
    memory_fraction: float
    max_context: int
    kv_cache_dtype: str
    offload: str
    gpu: str
    model: str
    model_path: str
    service: str
    tensor_parallel_size: int = 1
    cuda_visible_devices: str = "0"
    cpu_offload: bool = False
    cpu_offload_gb: int = 0
    vram_gb: float = 0.0
    total_vram_mb: int = 0
    host_ram_gb: float = 0.0
    host_cpu_cores: int = 0
    detection_tier: str = "unknown"
    model_sizing: Optional[Dict[str, Dict[str, Any]]] = None
    ple_offload_embedding: bool = False
    ple_offload_backend: str = "pinned"
    max_total_tokens: Optional[int] = None
    max_running_requests: int = 1
    chunked_prefill_size: int = 2048
    disable_radix_cache: bool = False
    disable_prefill_cuda_graph: bool = False
    cuda_graph_max_bs_decode: int = 8
    speculative_enabled: bool = False
    supported: bool = True
    unsupported_reason: str = ""
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        sizing = self.model_sizing or {}
        return {
            "profile": self.profile,
            "memory_fraction": self.memory_fraction,
            "max_context": self.max_context,
            "kv_cache_dtype": self.kv_cache_dtype,
            "offload": self.offload,
            "gpu": self.gpu,
            "model": self.model,
            "model_path": self.model_path,
            "service": self.service,
            "tensor_parallel_size": self.tensor_parallel_size,
            "cuda_visible_devices": self.cuda_visible_devices,
            "cpu_offload": self.cpu_offload,
            "cpu_offload_gb": self.cpu_offload_gb,
            "vram_gb": round(self.vram_gb, 2),
            "total_vram_mb": self.total_vram_mb,
            "host_ram_gb": round(self.host_ram_gb, 2),
            "host_cpu_cores": self.host_cpu_cores,
            "detection_tier": self.detection_tier,
            "ple_offload_embedding": self.ple_offload_embedding,
            "ple_offload_backend": self.ple_offload_backend,
            "max_total_tokens": self.max_total_tokens,
            "max_running_requests": self.max_running_requests,
            "chunked_prefill_size": self.chunked_prefill_size,
            "disable_radix_cache": self.disable_radix_cache,
            "disable_prefill_cuda_graph": self.disable_prefill_cuda_graph,
            "cuda_graph_max_bs_decode": self.cuda_graph_max_bs_decode,
            "speculative_enabled": self.speculative_enabled,
            "supported": self.supported,
            "unsupported_reason": self.unsupported_reason,
            "warnings": list(self.warnings),
            "model_sizing": sizing,
            "models": sizing,
        }

    def to_env(self) -> str:
        safe_reason = self.unsupported_reason.replace('"', "'")
        lines = [
            f"PROBED_PROFILE={self.profile}",
            f"PROBED_MODEL={self.model}",
            f"PROBED_MODEL_PATH={self.model_path}",
            f"PROBED_SERVICE={self.service}",
            f"PROBED_CONTEXT_LENGTH={self.max_context}",
            f"PROBED_MEM_FRACTION={self.memory_fraction}",
            f"PROBED_KV_CACHE_DTYPE={self.kv_cache_dtype}",
            f"PROBED_OFFLOAD={self.offload}",
            f"PROBED_CPU_OFFLOAD={'true' if self.cpu_offload else 'false'}",
            f"PROBED_CPU_OFFLOAD_GB={self.cpu_offload_gb}",
            f"PROBED_TP_SIZE={self.tensor_parallel_size}",
            f"PROBED_CUDA_VISIBLE_DEVICES={self.cuda_visible_devices}",
            f"PROBED_VRAM_GB={int(round(self.vram_gb))}",
            f'PROBED_GPU="{self.gpu}"',
            f"PROBED_PLE_OFFLOAD_EMBEDDING={'true' if self.ple_offload_embedding else 'false'}",
            f"PROBED_PLE_OFFLOAD_BACKEND={self.ple_offload_backend}",
            f"PROBED_MAX_TOTAL_TOKENS={'' if self.max_total_tokens is None else self.max_total_tokens}",
            f"PROBED_MAX_RUNNING_REQUESTS={self.max_running_requests}",
            f"PROBED_CHUNKED_PREFILL_SIZE={self.chunked_prefill_size}",
            f"PROBED_DISABLE_RADIX_CACHE={'true' if self.disable_radix_cache else 'false'}",
            f"PROBED_SPECULATIVE_ENABLED={'true' if self.speculative_enabled else 'false'}",
            f"PROBED_MODEL_SUPPORTED={'true' if self.supported else 'false'}",
            f'PROBED_MODEL_UNSUPPORTED_REASON="{safe_reason}"',
        ]
        return "\n".join(lines)

    def to_flags(self) -> str:
        if self.model == "qwen4-35b-a3b":
            flags = [
                f"--model-path {self.model_path}",
                f"--served-model-name {self.model}",
                "--trust-remote-code",
                "--tool-call-parser qwen4",
                "--reasoning-parser qwen4",
                "--qsa-indexer-dtype fp8_e4m3",
                "--linear-attn-prefill-backend flashinfer",
                "--linear-attn-decode-backend flashinfer",
                "--mamba-ssm-dtype bfloat16",
                f"--mem-fraction-static {self.memory_fraction}",
                f"--context-length {self.max_context}",
            ]
            if self.ple_offload_embedding:
                flags.append("--ple-offload-embedding")
                if self.ple_offload_backend and self.ple_offload_backend != "pinned":
                    flags.append(f"--ple-offload-backend {self.ple_offload_backend}")
            else:
                flags.append("--no-ple-offload-embedding")
            if self.disable_radix_cache:
                flags.append("--disable-radix-cache")
            if self.max_total_tokens is not None and self.max_total_tokens > 0:
                flags.append(f"--max-total-tokens {self.max_total_tokens}")
            if self.disable_prefill_cuda_graph:
                flags.append("--cuda-graph-backend-prefill disabled")
            flags.append(f"--cuda-graph-max-bs-decode {self.cuda_graph_max_bs_decode}")
            if self.speculative_enabled:
                flags.append(
                    "--speculative-algorithm NEXTN --speculative-num-steps 3 "
                    "--speculative-eagle-topk 1 --speculative-num-draft-tokens 4"
                )
            flags.append(f"--chunked-prefill-size {self.chunked_prefill_size}")
            flags.append(f"--max-running-requests {self.max_running_requests}")
            if self.tensor_parallel_size > 1:
                flags.append(f"--tensor-parallel-size {self.tensor_parallel_size}")
            return " ".join(flags)

        flags = [
            f"--model-path {self.model_path}",
            f"--served-model-name {self.model}",
            f"--mem-fraction-static {self.memory_fraction}",
            f"--context-length {self.max_context}",
        ]
        if self.cpu_offload and self.cpu_offload_gb > 0:
            flags.append(f"--cpu-offload-gb {self.cpu_offload_gb}")
        if self.tensor_parallel_size > 1:
            flags.append(f"--tensor-parallel-size {self.tensor_parallel_size}")
        return " ".join(flags)


# Known PCI device IDs mapping: device_id -> (name, vram_mb, compute_cap)
PCI_DEVICE_MAP: Dict[str, Tuple[str, int, float]] = {
    "0x2b85": ("NVIDIA GeForce RTX 5090", 32768, 12.0),
    "0x2b87": ("NVIDIA GeForce RTX 5080", 16384, 12.0),
    "0x2b89": ("NVIDIA GeForce RTX 5070 Ti", 16384, 12.0),
    "0x2684": ("NVIDIA GeForce RTX 4090", 24576, 8.9),
    "0x2704": ("NVIDIA GeForce RTX 4080", 16384, 8.9),
    "0x2786": ("NVIDIA GeForce RTX 4070", 12288, 8.9),
    "0x27e0": ("NVIDIA GeForce RTX 4070 Ti", 12288, 8.9),
    "0x2204": ("NVIDIA GeForce RTX 3090", 24576, 8.6),
    "0x2206": ("NVIDIA GeForce RTX 3080", 10240, 8.6),
    "0x2208": ("NVIDIA GeForce RTX 3080 Ti", 12288, 8.6),
    "0x2484": ("NVIDIA GeForce RTX 3070", 8192, 8.6),
    "0x2503": ("NVIDIA GeForce RTX 3060", 12288, 8.6),
    "0x2330": ("NVIDIA H100 80GB HBM3", 81920, 9.0),
    "0x2331": ("NVIDIA H100 PCIe", 81920, 9.0),
    "0x20b0": ("NVIDIA A100-SXM4-40GB", 40960, 8.0),
    "0x20b2": ("NVIDIA A100-PCIE-40GB", 40960, 8.0),
    "0x20b5": ("NVIDIA A100-SXM4-80GB", 81920, 8.0),
    "0x2230": ("NVIDIA RTX A6000", 49152, 8.6),
    "0x26b5": ("NVIDIA RTX 6000 Ada Generation", 49152, 8.9),
    "0x1c03": ("NVIDIA GeForce GTX 1060 6GB", 6144, 6.1),
    "0x1b80": ("NVIDIA GeForce GTX 1080", 8192, 6.1),
    "0x1e04": ("NVIDIA GeForce RTX 2080 Ti", 11264, 7.5),
    "0x1e84": ("NVIDIA GeForce RTX 2080", 8192, 7.5),
    "0x1eb8": ("NVIDIA Tesla T4", 16384, 7.5),
}


def estimate_compute_cap_from_name(name: str) -> float:
    n = name.upper()
    if any(k in n for k in ["5090", "5080", "5070", "GB200", "GB202", "BLACKWELL"]):
        return 12.0
    if any(k in n for k in ["SPARK"]):
        return 12.0
    if any(k in n for k in ["H100", "H200", "H800", "HOPPER", "GH200"]):
        return 9.0
    if any(k in n for k in ["4090", "4080", "4070", "4060", "L40", "L4", "6000 ADA"]):
        return 8.9
    if any(k in n for k in ["3090", "3080", "3070", "3060", "A100", "A6000", "A40", "A10", "PRO 6000"]):
        return 8.6
    if any(k in n for k in ["2080", "2070", "2060", "TITAN RTX", "T4", "TURING"]):
        return 7.5
    if any(k in n for k in ["V100", "VOLTA"]):
        return 7.0
    if any(k in n for k in ["1080", "1070", "1060", "P100", "P40", "PASCAL"]):
        return 6.1
    if any(k in n for k in ["980", "970", "MAXWELL"]):
        return 5.2
    return 8.0


def estimate_vram_from_name(name: str) -> int:
    n = name.upper()
    if "SPARK" in n:
        return 131072
    if "H200" in n:
        return 144384
    if "H100" in n or "A100-80" in n or "A100 80" in n:
        return 81920
    if "6000" in n:
        return 49152
    if "A100" in n:
        return 40960
    if "5090" in n:
        return 32768
    if "4090" in n and "LAPTOP" in n:
        return 16384
    if "4090" in n or "3090" in n:
        return 24576
    if "5080" in n or "5070 TI" in n or "4080" in n or "T4" in n:
        return 16384
    if "4070" in n or "3060" in n or "3080 TI" in n:
        return 12288
    if "3080" in n:
        return 10240
    if "3070" in n or "1080" in n or "2080" in n:
        return 8192
    if "1060" in n:
        return 6144
    return 0


def probe_system_resources(procfs_root: str = "/proc") -> SystemResources:
    """Reads /proc/meminfo and /proc/cpuinfo."""
    cpu_model = "unknown"
    cpu_cores = 0
    ram_total_mb = 0
    ram_available_mb = 0

    meminfo_path = os.path.join(procfs_root, "meminfo")
    if os.path.isfile(meminfo_path):
        try:
            with open(meminfo_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            ram_total_mb = int(parts[1]) // 1024
                    elif line.startswith("MemAvailable:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            ram_available_mb = int(parts[1]) // 1024
        except Exception:
            pass

    cpuinfo_path = os.path.join(procfs_root, "cpuinfo")
    if os.path.isfile(cpuinfo_path):
        try:
            with open(cpuinfo_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "model name" in line and cpu_model == "unknown":
                        cpu_model = line.split(":", 1)[1].strip()
                    elif line.startswith("processor"):
                        cpu_cores += 1
        except Exception:
            pass

    if cpu_cores == 0:
        cpu_cores = os.cpu_count() or 1
    if ram_total_mb == 0:
        # Fallback to sensible default
        ram_total_mb = 32768
        ram_available_mb = 16384

    return SystemResources(
        cpu_model=cpu_model,
        cpu_cores=cpu_cores,
        ram_total_mb=ram_total_mb,
        ram_available_mb=ram_available_mb,
    )


def probe_tier1_torch() -> Optional[List[GPUInfo]]:
    """Tier 1: PyTorch / CUDA runtime."""
    try:
        import torch  # type: ignore
        if not torch.cuda.is_available():
            return None
        count = torch.cuda.device_count()
        if count == 0:
            return None

        gpus: List[GPUInfo] = []
        for i in range(count):
            props = torch.cuda.get_device_properties(i)
            name = props.name
            total_mb = props.total_memory // (1024 * 1024)
            free_mb = None
            try:
                free_b, _ = torch.cuda.mem_get_info(i)
                free_mb = free_b // (1024 * 1024)
            except Exception:
                pass
            cc = float(f"{props.major}.{props.minor}")
            driver_ver = getattr(torch.version, "cuda", "unknown")
            gpus.append(
                GPUInfo(
                    index=i,
                    name=name,
                    memory_total_mb=total_mb,
                    memory_free_mb=free_mb,
                    compute_cap=cc,
                    driver="nvidia",
                    driver_version=str(driver_ver),
                    pci_bus_id=f"cuda:{i}",
                )
            )
        return gpus
    except Exception:
        return None


def probe_tier2_nvidia_smi(runner: Optional[Callable[[List[str]], str]] = None) -> Optional[List[GPUInfo]]:
    """Tier 2: nvidia-smi CLI query."""
    cmd = [
        "nvidia-smi",
        "--query-gpu=index,name,memory.total,memory.free,pci.bus_id,compute_cap,driver_version",
        "--format=csv,noheader,nounits",
    ]
    try:
        if runner is None:
            res = subprocess.run(cmd, capture_output=True, text=True, check=True)
            output = res.stdout
        else:
            output = runner(cmd)

        lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
        if not lines:
            return None

        gpus: List[GPUInfo] = []
        for line in lines:
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 7:
                continue
            idx = int(parts[0])
            name = parts[1]
            total_mb = int(parts[2])
            free_mb = int(parts[3])
            bus_id = parts[4]
            cc = float(parts[5])
            driver_ver = parts[6]
            gpus.append(
                GPUInfo(
                    index=idx,
                    name=name,
                    memory_total_mb=total_mb,
                    memory_free_mb=free_mb,
                    compute_cap=cc,
                    driver="nvidia",
                    driver_version=driver_ver,
                    pci_bus_id=bus_id,
                )
            )
        return gpus if gpus else None
    except Exception:
        return None


def probe_tier3_procfs_sysfs(
    procfs_root: str = "/proc", sysfs_root: str = "/sys"
) -> Optional[List[GPUInfo]]:
    """Tier 3: /proc/driver/nvidia/gpus/*/information and /sys/bus/pci/devices/* sysfs."""
    pci_dir = os.path.join(sysfs_root, "bus/pci/devices")
    if not os.path.isdir(pci_dir):
        return None

    # Load /proc/driver/nvidia/gpus/*/information map: bus_id -> info dict
    proc_info: Dict[str, Dict[str, str]] = {}
    proc_gpu_dir = os.path.join(procfs_root, "driver/nvidia/gpus")
    if os.path.isdir(proc_gpu_dir):
        try:
            for entry in os.listdir(proc_gpu_dir):
                info_path = os.path.join(proc_gpu_dir, entry, "information")
                if os.path.isfile(info_path):
                    p_data: Dict[str, str] = {}
                    with open(info_path, "r", encoding="utf-8", errors="ignore") as f:
                        for line in f:
                            if ":" in line:
                                k, v = line.split(":", 1)
                                p_data[k.strip()] = v.strip()
                    bus_loc = p_data.get("Bus Location", entry).strip()
                    proc_info[bus_loc] = p_data
                    # Also map standard forms
                    proc_info[entry] = p_data
        except Exception:
            pass

    found_gpus: List[GPUInfo] = []
    index = 0
    for dev_name in sorted(os.listdir(pci_dir)):
        dev_path = os.path.join(pci_dir, dev_name)
        vendor_path = os.path.join(dev_path, "vendor")
        class_path = os.path.join(dev_path, "class")

        if not (os.path.isfile(vendor_path) and os.path.isfile(class_path)):
            continue
        try:
            with open(vendor_path, "r", encoding="utf-8", errors="ignore") as f:
                vendor = f.read().strip().lower()
            with open(class_path, "r", encoding="utf-8", errors="ignore") as f:
                pci_class = f.read().strip().lower()
        except Exception:
            continue

        # Check NVIDIA vendor (0x10de) and display controller class (0x0300 or 0x0302)
        if vendor != "0x10de" or not (
            pci_class.startswith("0x0300") or pci_class.startswith("0x0302")
        ):
            continue

        # Determine driver
        driver = "unknown"
        driver_link = os.path.join(dev_path, "driver")
        if os.path.islink(driver_link) or os.path.exists(driver_link):
            try:
                driver = os.path.basename(os.readlink(driver_link))
            except Exception:
                pass

        # Determine VRAM size
        vram_mb = 0
        # Method A: resource1 file size
        res1_path = os.path.join(dev_path, "resource1")
        if os.path.isfile(res1_path):
            try:
                vram_mb = os.path.getsize(res1_path) // (1024 * 1024)
            except Exception:
                pass

        # Method B: resource file line 2 (BAR1)
        if vram_mb == 0:
            res_path = os.path.join(dev_path, "resource")
            if os.path.isfile(res_path):
                try:
                    with open(res_path, "r", encoding="utf-8", errors="ignore") as f:
                        lines = f.readlines()
                        if len(lines) >= 2:
                            parts = lines[1].strip().split()
                            if len(parts) >= 2:
                                start = int(parts[0], 16)
                                end = int(parts[1], 16)
                                if end > start:
                                    vram_mb = (end - start + 1) // (1024 * 1024)
                except Exception:
                    pass

        # Information from /proc if available
        p_data = proc_info.get(dev_name, {})
        name = p_data.get("Model")
        driver_ver = p_data.get("GPU Firmware", "unknown")

        dev_id = ""
        device_id_path = os.path.join(dev_path, "device")
        if os.path.isfile(device_id_path):
            try:
                with open(device_id_path, "r", encoding="utf-8", errors="ignore") as f:
                    dev_id = f.read().strip().lower()
            except Exception:
                pass

        # Match name and CC
        if not name:
            known_name, known_mb, known_cc = PCI_DEVICE_MAP.get(
                dev_id, (f"NVIDIA Device {dev_id}", 0, 0.0)
            )
            name = known_name
            if vram_mb == 0:
                vram_mb = known_mb
            cc = known_cc
        else:
            cc = estimate_compute_cap_from_name(name)

        if vram_mb == 0 and name:
            vram_mb = estimate_vram_from_name(name)

        found_gpus.append(
            GPUInfo(
                index=index,
                name=name or "NVIDIA GPU",
                memory_total_mb=vram_mb,
                memory_free_mb=None,
                compute_cap=cc,
                driver=driver,
                driver_version=driver_ver,
                pci_bus_id=dev_name,
            )
        )
        index += 1

    return found_gpus if found_gpus else None


def filter_compute_gpus(all_gpus: List[GPUInfo]) -> Tuple[List[GPUInfo], List[GPUInfo]]:
    """
    Filters devices according to requirements:
    - Exclude devices using vfio-pci or non-nvidia drivers
    - Exclude devices with Compute Capability < 8.0 (e.g. Pascal GTX 1060)
    Returns (valid_compute_gpus, excluded_gpus).
    """
    valid: List[GPUInfo] = []
    excluded: List[GPUInfo] = []
    for g in all_gpus:
        if g.driver != "nvidia":
            excluded.append(g)
        elif g.compute_cap < 8.0:
            excluded.append(g)
        else:
            valid.append(g)
    return valid, excluded


def evaluate_multi_gpu(
    valid_gpus: List[GPUInfo],
) -> Tuple[int, float, str, bool, GPUInfo]:
    """
    Multi-GPU evaluation:
    - If homogeneous compute GPUs:
        tensor_parallel_size = count
        effective VRAM = count * VRAM
        cuda_visible_devices = comma-separated indices
    - If heterogeneous:
        select primary compute GPU with largest VRAM and highest compute capability;
        set CUDA_VISIBLE_DEVICES to primary's index
    Returns (tp_size, eff_vram_gb, cuda_visible_devices, is_homogeneous, primary_gpu).
    """
    if not valid_gpus:
        raise ValueError("No valid compute GPUs found")

    if len(valid_gpus) == 1:
        g = valid_gpus[0]
        return 1, g.memory_total_mb / 1024.0, str(g.index), True, g

    ref = valid_gpus[0]
    is_homogeneous = True
    for g in valid_gpus[1:]:
        if g.compute_cap != ref.compute_cap:
            is_homogeneous = False
            break
        # Check VRAM similarity within 5%
        if abs(g.memory_total_mb - ref.memory_total_mb) > (0.05 * ref.memory_total_mb):
            is_homogeneous = False
            break

    if is_homogeneous:
        tp_size = len(valid_gpus)
        eff_vram_gb = sum(g.memory_total_mb for g in valid_gpus) / 1024.0
        cvd = ",".join(str(g.index) for g in valid_gpus)
        primary = valid_gpus[0]
        return tp_size, eff_vram_gb, cvd, True, primary
    else:
        # Heterogeneous: select primary with largest VRAM and highest CC
        primary = max(valid_gpus, key=lambda g: (g.memory_total_mb, g.compute_cap))
        tp_size = 1
        eff_vram_gb = primary.memory_total_mb / 1024.0
        cvd = str(primary.index)
        return tp_size, eff_vram_gb, cvd, False, primary


def is_wsl2(procfs_root: str = "/proc") -> bool:
    """Detect whether we are running inside WSL2 (overridable via HARNESS_SIMULATE_WSL2)."""
    sim = os.environ.get("HARNESS_SIMULATE_WSL2", "").strip().lower()
    if sim in ("1", "true", "yes"):
        return True
    if sim in ("0", "false", "no"):
        return False
    version_path = os.path.join(procfs_root, "version")
    if os.path.isfile(version_path):
        try:
            with open(version_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read().lower()
                if "microsoft" in content or "wsl" in content:
                    return True
        except Exception:
            pass
    return False


def parse_qwen4_precision(model_name: Optional[str]) -> str:
    """Resolve Qwen4 precision tier ('nvfp4' | 'fp8' | 'bf16') from selector or HF repo ID."""
    if not model_name:
        return "nvfp4"
    m = model_name.strip().lower()
    if m in ("qwen4-fp8", "qwen4-35b-a3b-fp8", "qwen/qwen4-35b-a3b-fp8") or m.endswith("-fp8"):
        return "fp8"
    if m in ("qwen4-bf16", "qwen4-35b-a3b-bf16", "qwen/qwen4-35b-a3b") or m.endswith("-bf16"):
        return "bf16"
    return "nvfp4"


def resolve_qwen4_model_path(precision: str = "nvfp4") -> str:
    """Map Qwen4 precision tier to verified HuggingFace checkpoint ID."""
    p = (precision or "nvfp4").strip().lower()
    if p == "fp8":
        return "Qwen/Qwen4-35B-A3B-FP8"
    if p == "bf16":
        return "Qwen/Qwen4-35B-A3B"
    return "RadixArk/Qwen4-35B-A3B-NVFP4"


def normalize_model_key(model_name: Optional[str]) -> Optional[str]:
    if not model_name:
        return None
    m = model_name.strip().lower()
    if "/" in m:
        m = m.split("/", 1)[1]
    if m in (
        "qwen4", "qwen4-35b", "qwen4-35b-a3b",
        "qwen4-nvfp4", "qwen4-35b-a3b-nvfp4",
        "qwen4-fp8", "qwen4-35b-a3b-fp8",
        "qwen4-bf16", "qwen4-35b-a3b-bf16",
    ):
        return "qwen4-35b-a3b"
    if m in ("ornith-1.5-35b", "ornith-35b", "35b"):
        return "ornith-1.5-35b"
    if m in ("qwen3.8-27b", "qwen3.8", "qwen-3.8-nvfp4", "27b-nvfp4", "qwen-3.8-q6", "27b-q6", "27b"):
        return "qwen3.8-27b"
    if m in ("ornith-1.5-9b", "ornith-9b", "9b"):
        return "ornith-1.5-9b"
    raise ValueError(
        f"Unknown --model value: {model_name} (valid: ornith-1.5-35b, qwen3.8-27b, ornith-1.5-9b, qwen4-35b-a3b)"
    )


def compute_dynamic_vram_spillover(
    effective_vram_gb: float,
    host_ram_gb: float,
    model_weights_gb: float,
    min_kv_gb: float,
    full_ctx_kv_gb: float,
    target_context: Optional[int] = None,
    memory_fraction: float = 0.88,
) -> Dict[str, Any]:
    """
    Continuous dynamic sizing helper:
    1. Attempts 100% GPU VRAM first for any GPU capacity.
    2. Only spills the deficit over to system RAM (--cpu-offload-gb) when model + KV cache
       cannot fit in usable_vram_gb (effective_vram_gb * memory_fraction).
    """
    usable_vram_gb = effective_vram_gb * memory_fraction

    # 1. Fits 100% in GPU VRAM at full 262144 context
    if usable_vram_gb >= (model_weights_gb + full_ctx_kv_gb):
        ctx = target_context if target_context else 262144
        return {
            "max_context": ctx,
            "memory_fraction": memory_fraction,
            "cpu_offload": False,
            "cpu_offload_gb": 0,
            "recommended_cpu_offload_gb": 0,
            "offload": "pure-gpu",
        }

    # 2. Fits 100% in GPU VRAM with scaled context (65536) when >64k is not forced
    if usable_vram_gb >= (model_weights_gb + min_kv_gb) and (
        target_context is None or target_context <= 65536
    ):
        ctx = min(target_context, 65536) if target_context else 65536
        full_deficit_gb = max(
            0, int(math.ceil((model_weights_gb + full_ctx_kv_gb) - usable_vram_gb))
        )
        can_spill_full = host_ram_gb >= max(24.0, full_deficit_gb * 2.0)
        return {
            "max_context": ctx,
            "memory_fraction": memory_fraction,
            "cpu_offload": False,
            "cpu_offload_gb": 0,
            "recommended_cpu_offload_gb": full_deficit_gb if can_spill_full else 0,
            "offload": "pure-gpu",
        }

    # 3. Spill over the deficit to system RAM when model weights + required KV exceed usable VRAM
    wants_full_ctx = target_context is not None and target_context >= 262144
    required_kv_gb = full_ctx_kv_gb if wants_full_ctx else min_kv_gb
    deficit_gb = max(1, int(math.ceil((model_weights_gb + required_kv_gb) - usable_vram_gb)))

    if host_ram_gb >= max(24.0, deficit_gb * 2.0):
        if wants_full_ctx:
            ctx = target_context or 262144
        elif effective_vram_gb >= 20.0:
            ctx = min(target_context, 65536) if target_context else 65536
        elif effective_vram_gb >= 14.0:
            base_ctx = 32768 if host_ram_gb >= 48.0 else 16384
            ctx = min(target_context, base_ctx) if target_context else base_ctx
        else:
            ctx = min(target_context, 16384) if target_context else 16384

        return {
            "max_context": ctx,
            "memory_fraction": memory_fraction,
            "cpu_offload": True,
            "cpu_offload_gb": deficit_gb,
            "recommended_cpu_offload_gb": deficit_gb,
            "offload": "cpu-offload",
        }

    # 4. Host RAM is too small for spillover: keep 100% GPU and step down context
    if usable_vram_gb >= (model_weights_gb + min_kv_gb):
        fallback_ctx = 65536
    elif effective_vram_gb >= 20.0:
        fallback_ctx = 32768
    else:
        fallback_ctx = 16384
    if target_context:
        fallback_ctx = min(target_context, fallback_ctx)

    return {
        "max_context": fallback_ctx,
        "memory_fraction": memory_fraction,
        "cpu_offload": False,
        "cpu_offload_gb": 0,
        "recommended_cpu_offload_gb": 0,
        "offload": "pure-gpu",
    }


def compute_model_runtime_limits(
    effective_vram_gb: float,
    cpu_offload: bool = False,
) -> Dict[str, Any]:
    """
    Computes default CUDA graph and Mamba SSM cache policy for hybrid Mamba/GDN
    models (Ornith-1.5-9B, Ornith-1.5-35B, Qwen3.8-27B, Qwen4-35B-A3B).

    All hardware tiers start with SGLang's full-performance defaults (prefill
    CUDA graphs enabled and auto Mamba cache sizing) and rely on the live
    startup + runtime progressive fallback ladder (disable prefill CUDA graph
    -> Mamba cache 8 -> 5 -> 3 with decode bs 4 -> context length ladder) to
    step down only when a machine/driver actually needs it.
    """
    return {
        "disable_prefill_cuda_graph": False,
        "prefill_cuda_graph_policy": "adaptive",
        "cuda_graph_max_bs_decode": 8,
        "max_mamba_cache_size": "auto",
        "mamba_cache_fallback_ladder": [8, 5, 3],
    }


def classify_qwen4_sizing(
    effective_vram_gb: float,
    host_ram_gb: float = 0.0,
    target_context: Optional[int] = None,
    primary_gpu: Optional[GPUInfo] = None,
    precision: str = "nvfp4",
    wsl2: bool = False,
) -> Dict[str, Any]:
    """
    Precision- and PLE-aware sizing for Qwen4-35B-A3B (NVFP4 default, FP8, BF16).

    Branches strictly on measured effective_vram_gb (not GPU name strings alone)
    so 48 GB PRO 6000 Ada and 96 GB PRO 6000 Blackwell get distinct PLE policies.
    """
    vram = effective_vram_gb
    gpu_name = (primary_gpu.name if primary_gpu else "NVIDIA GPU").lower()
    is_spark_gpu = "spark" in gpu_name
    prec = (precision or "nvfp4").strip().lower()
    model_path = resolve_qwen4_model_path(prec)
    warnings: List[str] = []

    def _unsupported(reason: str, mem_frac: float = 0.90) -> Dict[str, Any]:
        return {
            "model": "qwen4-35b-a3b",
            "model_path": model_path,
            "service": "sglang-qwen4-35b-a3b.service",
            "precision": prec,
            "max_context": 0,
            "max_total_tokens": 0,
            "memory_fraction": mem_frac,
            "cpu_offload": False,
            "cpu_offload_gb": 0,
            "recommended_cpu_offload_gb": 0,
            "ple_offload_embedding": True,
            "ple_offload_backend": "pinned",
            "max_running_requests": 1,
            "chunked_prefill_size": 512,
            "disable_radix_cache": True,
            "disable_prefill_cuda_graph": True,
            "cuda_graph_max_bs_decode": 4,
            "speculative_enabled": False,
            "offload": "unsupported",
            "supported": False,
            "unsupported_reason": reason,
            "warnings": [reason],
        }

    if prec == "fp8":
        if vram >= 78.0 or is_spark_gpu:
            ctx = min(target_context, 1048576) if target_context else 131072
            entry = {
                "model": "qwen4-35b-a3b",
                "model_path": model_path,
                "service": "sglang-qwen4-35b-a3b.service",
                "precision": prec,
                "max_context": ctx,
                "max_total_tokens": None,
                "memory_fraction": 0.92 if is_spark_gpu else 0.90,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "ple_offload_embedding": False,
                "ple_offload_backend": "pinned",
                "max_running_requests": 4,
                "chunked_prefill_size": 4096 if (vram >= 94.0 or is_spark_gpu) else 2048,
                "disable_radix_cache": False,
                "disable_prefill_cuda_graph": False,
                "cuda_graph_max_bs_decode": 8,
                "speculative_enabled": True,
                "offload": "unified-memory" if is_spark_gpu else "pure-gpu",
                "supported": True,
                "unsupported_reason": "",
                "warnings": warnings,
            }
        elif vram >= 44.0:
            if host_ram_gb >= 30.0:
                default_ctx = 131072 if vram >= 60.0 else 65536
                ctx = min(target_context, 1048576) if target_context else default_ctx
                max_toks = None if vram >= 60.0 else (min(target_context, 65536) if target_context else 65536)
                entry = {
                    "model": "qwen4-35b-a3b",
                    "model_path": model_path,
                    "service": "sglang-qwen4-35b-a3b.service",
                    "precision": prec,
                    "max_context": ctx,
                    "max_total_tokens": max_toks,
                    "memory_fraction": 0.90,
                    "cpu_offload": False,
                    "cpu_offload_gb": 0,
                    "recommended_cpu_offload_gb": 0,
                    "ple_offload_embedding": True,
                    "ple_offload_backend": "pinned",
                    "max_running_requests": 4,
                    "chunked_prefill_size": 2048,
                    "disable_radix_cache": False,
                    "disable_prefill_cuda_graph": False,
                    "cuda_graph_max_bs_decode": 8,
                    "speculative_enabled": True,
                    "offload": "ple-offload",
                    "supported": True,
                    "unsupported_reason": "",
                    "warnings": warnings,
                }
            else:
                return _unsupported(
                    f"Qwen4-35B-A3B FP8 with PLE offload on {vram:.1f} GB VRAM requires >=32 GB host RAM "
                    f"(~25 GiB pinned RAM for PLE table); detected {host_ram_gb:.1f} GB host RAM.",
                    mem_frac=0.90,
                )
        else:
            return _unsupported(
                f"Qwen4-35B-A3B FP8 (~56 GiB weights; ~37 GiB even with PLE offloaded) exceeds 32 GB VRAM "
                f"and requires >=44 GB VRAM; detected {vram:.1f} GB VRAM. Use qwen4-nvfp4 "
                f"(RadixArk/Qwen4-35B-A3B-NVFP4) on 32 GB GPUs.",
                mem_frac=0.93 if vram >= 30.0 else (0.90 if vram >= 20.0 else 0.88),
            )

    elif prec == "bf16":
        if vram >= 120.0 or is_spark_gpu:
            ctx = min(target_context, 1048576) if target_context else 131072
            entry = {
                "model": "qwen4-35b-a3b",
                "model_path": model_path,
                "service": "sglang-qwen4-35b-a3b.service",
                "precision": prec,
                "max_context": ctx,
                "max_total_tokens": None,
                "memory_fraction": 0.92 if is_spark_gpu else 0.90,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "ple_offload_embedding": False,
                "ple_offload_backend": "pinned",
                "max_running_requests": 4,
                "chunked_prefill_size": 2048,
                "disable_radix_cache": False,
                "disable_prefill_cuda_graph": False,
                "cuda_graph_max_bs_decode": 8,
                "speculative_enabled": True,
                "offload": "unified-memory" if is_spark_gpu else "pure-gpu",
                "supported": True,
                "unsupported_reason": "",
                "warnings": warnings,
            }
        elif vram >= 78.0:
            if host_ram_gb >= 60.0:
                ctx = min(target_context, 1048576) if target_context else 131072
                max_toks = min(target_context, 65536) if target_context else 65536
                entry = {
                    "model": "qwen4-35b-a3b",
                    "model_path": model_path,
                    "service": "sglang-qwen4-35b-a3b.service",
                    "precision": prec,
                    "max_context": ctx,
                    "max_total_tokens": max_toks,
                    "memory_fraction": 0.90,
                    "cpu_offload": False,
                    "cpu_offload_gb": 0,
                    "recommended_cpu_offload_gb": 0,
                    "ple_offload_embedding": True,
                    "ple_offload_backend": "pinned",
                    "max_running_requests": 4,
                    "chunked_prefill_size": 2048,
                    "disable_radix_cache": False,
                    "disable_prefill_cuda_graph": False,
                    "cuda_graph_max_bs_decode": 8,
                    "speculative_enabled": True,
                    "offload": "ple-offload",
                    "supported": True,
                    "unsupported_reason": "",
                    "warnings": warnings,
                }
            else:
                return _unsupported(
                    f"Qwen4-35B-A3B BF16 with PLE offload on {vram:.1f} GB VRAM requires >=64 GB host RAM "
                    f"(~45 GiB pinned RAM); detected {host_ram_gb:.1f} GB host RAM.",
                    mem_frac=0.90,
                )
        else:
            return _unsupported(
                f"Qwen4-35B-A3B BF16 (~105.9 GiB weights; ~66 GiB with PLE offloaded) requires >=80 GB VRAM; "
                f"detected {vram:.1f} GB VRAM. Use qwen4-fp8 or qwen4-nvfp4.",
                mem_frac=0.90 if vram >= 20.0 else 0.88,
            )

    else:
        # NVFP4 default (RadixArk/Qwen4-35B-A3B-NVFP4, ~43.7 GiB total, ~27.9-29.6 GiB w/ PLE offload)
        if vram >= 78.0 or is_spark_gpu:
            ctx = min(target_context, 1048576) if target_context else 262144
            entry = {
                "model": "qwen4-35b-a3b",
                "model_path": model_path,
                "service": "sglang-qwen4-35b-a3b.service",
                "precision": prec,
                "max_context": ctx,
                "max_total_tokens": None,
                "memory_fraction": 0.92 if is_spark_gpu else 0.90,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "ple_offload_embedding": False,
                "ple_offload_backend": "pinned",
                "max_running_requests": 4,
                "chunked_prefill_size": 4096,
                "disable_radix_cache": False,
                "disable_prefill_cuda_graph": False,
                "cuda_graph_max_bs_decode": 8,
                "speculative_enabled": True,
                "offload": "unified-memory" if is_spark_gpu else "pure-gpu",
                "supported": True,
                "unsupported_reason": "",
                "warnings": warnings,
            }
        elif vram >= 60.0:
            ctx = min(target_context, 1048576) if target_context else 131072
            entry = {
                "model": "qwen4-35b-a3b",
                "model_path": model_path,
                "service": "sglang-qwen4-35b-a3b.service",
                "precision": prec,
                "max_context": ctx,
                "max_total_tokens": None,
                "memory_fraction": 0.90,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "ple_offload_embedding": False,
                "ple_offload_backend": "pinned",
                "max_running_requests": 4,
                "chunked_prefill_size": 2048,
                "disable_radix_cache": False,
                "disable_prefill_cuda_graph": False,
                "cuda_graph_max_bs_decode": 8,
                "speculative_enabled": True,
                "offload": "pure-gpu",
                "supported": True,
                "unsupported_reason": "",
                "warnings": warnings,
            }
        elif vram >= 44.0:
            if host_ram_gb >= 30.0:
                ctx = min(target_context, 1048576) if target_context else 131072
                max_toks = min(target_context, 65536) if target_context else 65536
                entry = {
                    "model": "qwen4-35b-a3b",
                    "model_path": model_path,
                    "service": "sglang-qwen4-35b-a3b.service",
                    "precision": prec,
                    "max_context": ctx,
                    "max_total_tokens": max_toks,
                    "memory_fraction": 0.90,
                    "cpu_offload": False,
                    "cpu_offload_gb": 0,
                    "recommended_cpu_offload_gb": 0,
                    "ple_offload_embedding": True,
                    "ple_offload_backend": "pinned",
                    "max_running_requests": 4,
                    "chunked_prefill_size": 2048,
                    "disable_radix_cache": False,
                    "disable_prefill_cuda_graph": False,
                    "cuda_graph_max_bs_decode": 8,
                    "speculative_enabled": True,
                    "offload": "ple-offload",
                    "supported": True,
                    "unsupported_reason": "",
                    "warnings": warnings,
                }
            else:
                return _unsupported(
                    f"Qwen4-35B-A3B NVFP4 with PLE offload on {vram:.1f} GB VRAM requires >=32 GB host RAM "
                    f"(~25 GiB pinned RAM for PLE table); detected {host_ram_gb:.1f} GB host RAM.",
                    mem_frac=0.90,
                )
        elif vram >= 30.0:
            if host_ram_gb >= 30.0:
                ctx = min(target_context, 16384) if target_context else 16384
                max_toks = min(target_context, 16384) if target_context else 16384
                entry = {
                    "model": "qwen4-35b-a3b",
                    "model_path": model_path,
                    "service": "sglang-qwen4-35b-a3b.service",
                    "precision": prec,
                    "max_context": ctx,
                    "max_total_tokens": max_toks,
                    "memory_fraction": 0.93,
                    "cpu_offload": False,
                    "cpu_offload_gb": 0,
                    "recommended_cpu_offload_gb": 0,
                    "ple_offload_embedding": True,
                    "ple_offload_backend": "pinned",
                    "max_running_requests": 4,
                    "chunked_prefill_size": 512,
                    "disable_radix_cache": True,
                    "disable_prefill_cuda_graph": True,
                    "cuda_graph_max_bs_decode": 4,
                    "speculative_enabled": True,
                    "offload": "ple-offload",
                    "supported": True,
                    "unsupported_reason": "",
                    "warnings": warnings,
                }
            else:
                return _unsupported(
                    f"Qwen4-35B-A3B NVFP4 on {vram:.1f} GB VRAM requires >=32 GB host RAM for PLE embedding "
                    f"offload (~25 GiB pinned RAM); detected {host_ram_gb:.1f} GB host RAM. "
                    f"Use ornith-1.5-35b or qwen3.8-27b.",
                    mem_frac=0.93,
                )
        else:
            rec = "ornith-1.5-35b or qwen3.8-27b on 24 GB GPUs" if vram >= 20.0 else "ornith-1.5-9b on <20 GB GPUs"
            return _unsupported(
                f"Qwen4-35B-A3B requires >=32 GB VRAM (NVFP4 + PLE offload uses ~27.9-29.6 GiB VRAM + ~25 GiB host RAM); "
                f"detected {vram:.1f} GB VRAM. Use {rec}.",
                mem_frac=0.90 if vram >= 20.0 else 0.88,
            )

    if entry["supported"] and entry["ple_offload_embedding"] and wsl2 and 30.0 <= host_ram_gb < 50.0:
        entry["warnings"].append(
            f"WSL2 caps pinned host memory at ~50% of allocated RAM; detected {host_ram_gb:.1f} GB RAM (<50 GB). "
            "Recommend increasing .wslconfig memory=56GB+ or switching PLE offload backend to file "
            "(SGLANG_QWEN4_PLE_ARGS='--ple-offload-embedding --ple-offload-backend file')."
        )

    return entry


def classify_model_sizing(
    effective_vram_gb: float,
    host_ram_gb: float = 0.0,
    target_context: Optional[int] = None,
    primary_gpu: Optional[GPUInfo] = None,
    qwen4_precision: str = "nvfp4",
    wsl2: Optional[bool] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Computes tailored settings (max_context, memory_fraction, cpu_offload, cpu_offload_gb,
    offload, max_mamba_cache_size, cuda_graph_max_bs_decode, disable_prefill_cuda_graph)
    for each local model family (ornith-1.5-35b, qwen3.8-27b, ornith-1.5-9b, qwen4-35b-a3b)
    using continuous 100% GPU first sizing with dynamic CPU RAM spillover only when VRAM is exceeded.
    """
    sizing = _classify_model_sizing_raw(
        effective_vram_gb=effective_vram_gb,
        host_ram_gb=host_ram_gb,
        target_context=target_context,
        primary_gpu=primary_gpu,
    )
    is_wsl2_env = is_wsl2() if wsl2 is None else wsl2
    sizing["qwen4-35b-a3b"] = classify_qwen4_sizing(
        effective_vram_gb=effective_vram_gb,
        host_ram_gb=host_ram_gb,
        target_context=target_context,
        primary_gpu=primary_gpu,
        precision=qwen4_precision,
        wsl2=is_wsl2_env,
    )
    for entry in sizing.values():
        limits = compute_model_runtime_limits(
            effective_vram_gb=effective_vram_gb,
            cpu_offload=bool(entry.get("cpu_offload", False)),
        )
        for k, v in limits.items():
            entry.setdefault(k, v)
    return sizing


def _classify_model_sizing_raw(
    effective_vram_gb: float,
    host_ram_gb: float = 0.0,
    target_context: Optional[int] = None,
    primary_gpu: Optional[GPUInfo] = None,
) -> Dict[str, Dict[str, Any]]:
    vram = effective_vram_gb
    gpu_name = (primary_gpu.name if primary_gpu else "NVIDIA GPU").lower()
    is_spark = vram >= 100.0 or "spark" in gpu_name
    is_pro6000 = (not is_spark) and (vram >= 44.0 or "pro 6000" in gpu_name or "pro-6000" in gpu_name)

    if vram >= 30.0 or is_spark or is_pro6000:
        base_offload = "unified-memory" if "spark" in gpu_name else "pure-gpu"
        ornith_35b_mem = 0.92 if is_spark else (0.90 if is_pro6000 else 0.88)

        o35_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=max(vram, 32.0),
            host_ram_gb=host_ram_gb,
            model_weights_gb=19.0,
            min_kv_gb=2.0,
            full_ctx_kv_gb=9.0,
            target_context=target_context,
            memory_fraction=ornith_35b_mem,
        )
        ornith_35b_ctx = 512000 if ("spark" in gpu_name and not target_context) else o35_dyn["max_context"]

        q27_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=max(vram, 32.0),
            host_ram_gb=host_ram_gb,
            model_weights_gb=18.0,
            min_kv_gb=8.2,
            full_ctx_kv_gb=8.4,
            target_context=target_context,
            memory_fraction=0.88,
        )
        qwen_27b_ctx = q27_dyn["max_context"]

        o9_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=max(vram, 32.0),
            host_ram_gb=host_ram_gb,
            model_weights_gb=5.5,
            min_kv_gb=2.0,
            full_ctx_kv_gb=6.0,
            target_context=target_context,
            memory_fraction=0.88,
        )
        ornith_9b_ctx = o9_dyn["max_context"]

        return {
            "ornith-1.5-35b": {
                "model": "ornith-1.5-35b",
                "model_path": "ornith-ai/Ornith-1.5-35B-A3B-NVFP4",
                "service": "sglang-ornith-1.5-35b.service",
                "max_context": ornith_35b_ctx,
                "memory_fraction": ornith_35b_mem,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "offload": base_offload,
            },
            "qwen3.8-27b": {
                "model": "qwen3.8-27b",
                "model_path": "nvidia/Qwen3.8-27B-NVFP4",
                "service": "sglang-qwen3.8-27b.service",
                "max_context": qwen_27b_ctx,
                "memory_fraction": 0.88,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "offload": base_offload,
            },
            "ornith-1.5-9b": {
                "model": "ornith-1.5-9b",
                "model_path": "ornith-ai/Ornith-1.5-9B-NVFP4",
                "service": "sglang-ornith-1.5-9b.service",
                "max_context": ornith_9b_ctx,
                "memory_fraction": 0.88,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "offload": base_offload,
            },
        }

    elif vram >= 20.0:
        # 20 GB <= VRAM < 30 GB (e.g., RTX 4090 / RTX 3090 24 GB, or 20 GB GPU)
        o35_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=vram,
            host_ram_gb=host_ram_gb,
            model_weights_gb=19.0,
            min_kv_gb=2.0,
            full_ctx_kv_gb=9.5,
            target_context=target_context,
            memory_fraction=0.88,
        )
        q27_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=vram,
            host_ram_gb=host_ram_gb,
            model_weights_gb=18.5,
            min_kv_gb=8.0,
            full_ctx_kv_gb=8.4,
            target_context=target_context,
            memory_fraction=0.88,
        )
        o9_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=vram,
            host_ram_gb=host_ram_gb,
            model_weights_gb=5.5,
            min_kv_gb=2.0,
            full_ctx_kv_gb=6.0,
            target_context=target_context,
            memory_fraction=0.88,
        )

        return {
            "ornith-1.5-35b": {
                "model": "ornith-1.5-35b",
                "model_path": "ornith-ai/Ornith-1.5-35B-A3B-NVFP4",
                "service": "sglang-ornith-1.5-35b.service",
                **o35_dyn,
            },
            "qwen3.8-27b": {
                "model": "qwen3.8-27b",
                "model_path": "nvidia/Qwen3.8-27B-NVFP4",
                "service": "sglang-qwen3.8-27b.service",
                **q27_dyn,
            },
            "ornith-1.5-9b": {
                "model": "ornith-1.5-9b",
                "model_path": "ornith-ai/Ornith-1.5-9B-NVFP4",
                "service": "sglang-ornith-1.5-9b.service",
                **o9_dyn,
            },
        }

    elif vram >= 14.0:
        # 14 GB <= VRAM < 20 GB (e.g., RTX 4080 / RTX 5080 16 GB)
        req_kv = 8.5 if host_ram_gb >= 48.0 else 6.5
        heavy_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=vram,
            host_ram_gb=max(host_ram_gb, 32.0),
            model_weights_gb=19.0,
            min_kv_gb=req_kv,
            full_ctx_kv_gb=9.5,
            target_context=target_context,
            memory_fraction=0.88,
        )
        o9_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=vram,
            host_ram_gb=host_ram_gb,
            model_weights_gb=5.5,
            min_kv_gb=2.0,
            full_ctx_kv_gb=6.0,
            target_context=target_context,
            memory_fraction=0.88,
        )

        return {
            "ornith-1.5-35b": {
                "model": "ornith-1.5-35b",
                "model_path": "ornith-ai/Ornith-1.5-35B-A3B-NVFP4",
                "service": "sglang-ornith-1.5-35b.service",
                **heavy_dyn,
            },
            "qwen3.8-27b": {
                "model": "qwen3.8-27b",
                "model_path": "nvidia/Qwen3.8-27B-NVFP4",
                "service": "sglang-qwen3.8-27b.service",
                **heavy_dyn,
            },
            "ornith-1.5-9b": {
                "model": "ornith-1.5-9b",
                "model_path": "ornith-ai/Ornith-1.5-9B-NVFP4",
                "service": "sglang-ornith-1.5-9b.service",
                **o9_dyn,
            },
        }

    elif vram >= 8.0:
        # 8 GB <= VRAM < 14 GB (e.g., RTX 4070 12 GB / RTX 3070 8 GB)
        default_o9_ctx = 65536 if vram >= 12.0 else 32768
        o9_ctx = min(target_context, default_o9_ctx) if target_context else default_o9_ctx
        heavy_dyn = compute_dynamic_vram_spillover(
            effective_vram_gb=12.0,
            host_ram_gb=max(host_ram_gb, 32.0),
            model_weights_gb=19.0,
            min_kv_gb=6.5,
            full_ctx_kv_gb=9.5,
            target_context=target_context,
            memory_fraction=0.85,
        )

        return {
            "ornith-1.5-35b": {
                "model": "ornith-1.5-35b",
                "model_path": "ornith-ai/Ornith-1.5-35B-A3B-NVFP4",
                "service": "sglang-ornith-1.5-35b.service",
                **heavy_dyn,
            },
            "qwen3.8-27b": {
                "model": "qwen3.8-27b",
                "model_path": "nvidia/Qwen3.8-27B-NVFP4",
                "service": "sglang-qwen3.8-27b.service",
                **heavy_dyn,
            },
            "ornith-1.5-9b": {
                "model": "ornith-1.5-9b",
                "model_path": "ornith-ai/Ornith-1.5-9B-NVFP4",
                "service": "sglang-ornith-1.5-9b.service",
                "max_context": o9_ctx,
                "memory_fraction": 0.85,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "offload": "pure-gpu",
            },
        }

    else:
        # Fallback (< 8 GB VRAM)
        o9_ctx = target_context if target_context else 32768
        heavy_ctx = min(target_context, 16384) if target_context else 16384
        return {
            "ornith-1.5-35b": {
                "model": "ornith-1.5-35b",
                "model_path": "ornith-ai/Ornith-1.5-35B-A3B-NVFP4",
                "service": "sglang-ornith-1.5-35b.service",
                "max_context": heavy_ctx,
                "memory_fraction": 0.80,
                "cpu_offload": True,
                "cpu_offload_gb": 16,
                "recommended_cpu_offload_gb": 16,
                "offload": "cpu-offload",
            },
            "qwen3.8-27b": {
                "model": "qwen3.8-27b",
                "model_path": "nvidia/Qwen3.8-27B-NVFP4",
                "service": "sglang-qwen3.8-27b.service",
                "max_context": heavy_ctx,
                "memory_fraction": 0.80,
                "cpu_offload": True,
                "cpu_offload_gb": 16,
                "recommended_cpu_offload_gb": 16,
                "offload": "cpu-offload",
            },
            "ornith-1.5-9b": {
                "model": "ornith-1.5-9b",
                "model_path": "ornith-ai/Ornith-1.5-9B-NVFP4",
                "service": "sglang-ornith-1.5-9b.service",
                "max_context": o9_ctx,
                "memory_fraction": 0.80,
                "cpu_offload": False,
                "cpu_offload_gb": 0,
                "recommended_cpu_offload_gb": 0,
                "offload": "pure-gpu",
            },
        }


def classify_profile(
    effective_vram_gb: float,
    primary_gpu: Optional[GPUInfo] = None,
    host_ram_gb: float = 0.0,
    host_cpu_cores: int = 0,
    target_context: Optional[int] = None,
    tp_size: int = 1,
    cuda_visible_devices: str = "0",
    tier: str = "unknown",
    selected_model: Optional[str] = None,
    wsl2: Optional[bool] = None,
) -> ProbedProfile:
    """
    Sizing & Model Selection Matrix:
      - Total VRAM >= 30 GB:
          Model ornith-1.5-35b, ctx 262144, static mem 0.88 (or 0.92 for >=100GB), cpu_offload: false, cpu_offload_gb: 0
      - 20 GB <= VRAM < 30 GB:
          Pure GPU: ctx 65536, cpu_offload: false
          Target ctx forced/requested >= 256k AND host RAM >= 32GB: ctx 262144, cpu_offload: true, cpu_offload_gb: 8
      - 14 GB <= VRAM < 20 GB:
          Model ornith-1.5-9b, ctx 262144, static mem 0.88, cpu_offload: false
      - 8 GB <= VRAM < 14 GB:
          Model ornith-1.5-9b, ctx 32768-65536, static mem 0.85, cpu_offload: false
      - VRAM < 8 GB:
          Fallback profile
      - Guarded CPU Offloading:
          Strict rule: CPU offloading is NEVER enabled when the GPU VRAM can hold the target context.
    """
    vram = effective_vram_gb
    gpu_name = primary_gpu.name if primary_gpu else "NVIDIA GPU"
    total_vram_mb = int(round(vram * 1024))

    if vram >= 100.0 or "spark" in gpu_name.lower():
        profile = "rtx-spark"
        default_model = "ornith-1.5-35b"
    elif vram >= 44.0 or "pro 6000" in gpu_name.lower() or "pro-6000" in gpu_name.lower():
        profile = "rtx-pro-6000"
        default_model = "ornith-1.5-35b"
    elif vram >= 30.0:
        profile = "rtx-5090"
        default_model = "ornith-1.5-35b"
    elif vram >= 20.0:
        profile = "rtx-4090"
        default_model = "ornith-1.5-35b"
    elif vram >= 14.0:
        profile = "rtx-4080"
        default_model = "ornith-1.5-9b"
    elif vram >= 8.0:
        profile = "rtx-4070"
        default_model = "ornith-1.5-9b"
    else:
        profile = "fallback"
        default_model = "ornith-1.5-9b"

    norm_model = normalize_model_key(selected_model) if selected_model else default_model
    qwen4_prec = parse_qwen4_precision(selected_model) if norm_model == "qwen4-35b-a3b" else "nvfp4"

    model_sizing = classify_model_sizing(
        effective_vram_gb=vram,
        host_ram_gb=host_ram_gb,
        target_context=target_context,
        primary_gpu=primary_gpu,
        qwen4_precision=qwen4_prec,
        wsl2=wsl2,
    )

    chosen = model_sizing[norm_model or default_model]

    model = chosen["model"]
    model_path = chosen["model_path"]
    service = chosen["service"]
    max_context = chosen["max_context"]
    memory_fraction = chosen["memory_fraction"]
    offload = chosen["offload"]
    cpu_offload = chosen["cpu_offload"]
    cpu_offload_gb = chosen["cpu_offload_gb"]
    if model == "qwen4-35b-a3b":
        kv_cache_dtype = "auto"
    elif model == "qwen3.8-27b":
        kv_cache_dtype = "fp8_e4m3"
    else:
        kv_cache_dtype = "nvfp4"

    chosen_warnings = list(chosen.get("warnings", []))
    supported = bool(chosen.get("supported", True))
    unsupported_reason = str(chosen.get("unsupported_reason", ""))
    if not supported and unsupported_reason and unsupported_reason not in chosen_warnings:
        chosen_warnings.append(unsupported_reason)

    # Ensure display name has VRAM if not already
    display_gpu = gpu_name
    if "GB" not in display_gpu and total_vram_mb > 0:
        display_gpu = f"{gpu_name} ({int(round(vram))}GB)"

    return ProbedProfile(
        profile=profile,
        memory_fraction=memory_fraction,
        max_context=max_context,
        kv_cache_dtype=kv_cache_dtype,
        offload=offload,
        gpu=display_gpu,
        model=model,
        model_path=model_path,
        service=service,
        tensor_parallel_size=tp_size,
        cuda_visible_devices=cuda_visible_devices,
        cpu_offload=cpu_offload,
        cpu_offload_gb=cpu_offload_gb,
        vram_gb=vram,
        total_vram_mb=total_vram_mb,
        host_ram_gb=host_ram_gb,
        host_cpu_cores=host_cpu_cores,
        detection_tier=tier,
        model_sizing=model_sizing,
        ple_offload_embedding=bool(chosen.get("ple_offload_embedding", False)),
        ple_offload_backend=str(chosen.get("ple_offload_backend", "pinned")),
        max_total_tokens=chosen.get("max_total_tokens", None),
        max_running_requests=int(chosen.get("max_running_requests", 1)),
        chunked_prefill_size=int(chosen.get("chunked_prefill_size", 2048)),
        disable_radix_cache=bool(chosen.get("disable_radix_cache", False)),
        disable_prefill_cuda_graph=bool(chosen.get("disable_prefill_cuda_graph", False)),
        cuda_graph_max_bs_decode=int(chosen.get("cuda_graph_max_bs_decode", 8)),
        speculative_enabled=bool(chosen.get("speculative_enabled", False)),
        supported=supported,
        unsupported_reason=unsupported_reason,
        warnings=chosen_warnings,
    )


class HardwareProbe:
    """Orchestrates multi-tier GPU and host resource detection."""

    def __init__(
        self,
        procfs_root: str = "/proc",
        sysfs_root: str = "/sys",
        smi_runner: Optional[Callable[[List[str]], str]] = None,
    ):
        self.procfs_root = procfs_root
        self.sysfs_root = sysfs_root
        self.smi_runner = smi_runner

    def probe(
        self,
        override_gpu: Optional[str] = None,
        target_context: Optional[int] = None,
        model: Optional[str] = None,
    ) -> ProbedProfile:
        resources = probe_system_resources(self.procfs_root)
        host_ram_gb = resources.ram_total_mb / 1024.0
        host_cpu_cores = resources.cpu_cores
        wsl2 = is_wsl2(self.procfs_root)

        if override_gpu:
            return self._handle_override(
                override_gpu,
                target_context,
                host_ram_gb,
                host_cpu_cores,
                model=model,
                wsl2=wsl2,
            )

        # Tier 1: PyTorch / CUDA
        tier = "torch"
        all_gpus = probe_tier1_torch()

        # Tier 2: nvidia-smi
        if not all_gpus:
            tier = "nvidia-smi"
            all_gpus = probe_tier2_nvidia_smi(self.smi_runner)

        # Tier 3: /proc & /sys sysfs
        if not all_gpus:
            tier = "procfs-sysfs"
            all_gpus = probe_tier3_procfs_sysfs(self.procfs_root, self.sysfs_root)

        if not all_gpus:
            # Complete fallback
            return classify_profile(
                effective_vram_gb=0.0,
                primary_gpu=None,
                host_ram_gb=host_ram_gb,
                host_cpu_cores=host_cpu_cores,
                target_context=target_context,
                tier="fallback",
                selected_model=model,
                wsl2=wsl2,
            )

        # Device Filtering
        valid_gpus, excluded_gpus = filter_compute_gpus(all_gpus)

        if not valid_gpus:
            # All available devices were filtered (e.g. vfio-pci or CC < 8.0)
            return classify_profile(
                effective_vram_gb=0.0,
                primary_gpu=None,
                host_ram_gb=host_ram_gb,
                host_cpu_cores=host_cpu_cores,
                target_context=target_context,
                tier=f"{tier}-filtered",
                selected_model=model,
                wsl2=wsl2,
            )

        # Multi-GPU evaluation
        tp_size, eff_vram_gb, cvd, is_homo, primary = evaluate_multi_gpu(valid_gpus)

        return classify_profile(
            effective_vram_gb=eff_vram_gb,
            primary_gpu=primary,
            host_ram_gb=host_ram_gb,
            host_cpu_cores=host_cpu_cores,
            target_context=target_context,
            tp_size=tp_size,
            cuda_visible_devices=cvd,
            tier=tier,
            selected_model=model,
            wsl2=wsl2,
        )

    def _handle_override(
        self,
        override_gpu: str,
        target_context: Optional[int],
        host_ram_gb: float,
        host_cpu_cores: int,
        model: Optional[str] = None,
        wsl2: Optional[bool] = None,
    ) -> ProbedProfile:
        norm = override_gpu.lower()
        if norm in ("rtx-5090", "5090"):
            primary = GPUInfo(
                index=0,
                name="NVIDIA GeForce RTX 5090 (32GB)",
                memory_total_mb=32768,
                compute_cap=12.0,
            )
            vram = 32.0
        elif norm in ("rtx-pro-6000", "pro-6000", "6000"):
            primary = GPUInfo(
                index=0,
                name="NVIDIA RTX PRO 6000",
                memory_total_mb=49152,
                compute_cap=8.9,
            )
            vram = 48.0
        elif norm in ("rtx-spark", "spark"):
            primary = GPUInfo(
                index=0,
                name="NVIDIA RTX Spark 128GB Unified Memory",
                memory_total_mb=131072,
                compute_cap=12.0,
            )
            vram = 128.0
        elif norm in ("rtx-4090", "4090"):
            primary = GPUInfo(
                index=0,
                name="NVIDIA GeForce RTX 4090 (24GB)",
                memory_total_mb=24576,
                compute_cap=8.9,
            )
            vram = 24.0
        elif norm in ("rtx-4080", "4080"):
            primary = GPUInfo(
                index=0,
                name="NVIDIA GeForce RTX 4080 (16GB)",
                memory_total_mb=16384,
                compute_cap=8.9,
            )
            vram = 16.0
        elif norm in ("rtx-4070", "4070"):
            primary = GPUInfo(
                index=0,
                name="NVIDIA GeForce RTX 4070 (12GB)",
                memory_total_mb=12288,
                compute_cap=8.9,
            )
            vram = 12.0
        elif norm == "fallback":
            primary = GPUInfo(
                index=0,
                name="unknown GPU device",
                memory_total_mb=0,
                compute_cap=0.0,
            )
            vram = 0.0
        elif "," in override_gpu:
            parts = [p.strip() for p in override_gpu.split(",")]
            g_name = parts[0] if parts and parts[0] else "NVIDIA GPU"
            try:
                vram_mb = int(float(parts[1])) if len(parts) >= 2 and parts[1] else estimate_vram_from_name(g_name)
            except ValueError:
                vram_mb = estimate_vram_from_name(g_name)
            try:
                cc = float(parts[2]) if len(parts) >= 3 and parts[2] else estimate_compute_cap_from_name(g_name)
            except ValueError:
                cc = estimate_compute_cap_from_name(g_name)
            if cc < 8.0:
                return classify_profile(
                    effective_vram_gb=0.0,
                    primary_gpu=None,
                    host_ram_gb=host_ram_gb,
                    host_cpu_cores=host_cpu_cores,
                    target_context=target_context,
                    tp_size=1,
                    cuda_visible_devices="0",
                    tier="override-filtered",
                    selected_model=model,
                    wsl2=wsl2,
                )
            primary = GPUInfo(
                index=0,
                name=g_name,
                memory_total_mb=vram_mb,
                compute_cap=cc,
            )
            vram = vram_mb / 1024.0
        else:
            raise ValueError(
                f"Unknown --override-gpu value: {override_gpu} (valid: rtx-5090, rtx-pro-6000, rtx-spark, rtx-4090, rtx-4080, rtx-4070, fallback)"
            )

        return classify_profile(
            effective_vram_gb=vram,
            primary_gpu=primary,
            host_ram_gb=host_ram_gb,
            host_cpu_cores=host_cpu_cores,
            target_context=target_context,
            tp_size=1,
            cuda_visible_devices="0",
            tier="override",
            selected_model=model,
            wsl2=wsl2,
        )


def probe_hardware(
    override_gpu: Optional[str] = None,
    target_context: Optional[int] = None,
    procfs_root: str = "/proc",
    sysfs_root: str = "/sys",
    smi_runner: Optional[Callable[[List[str]], str]] = None,
    model: Optional[str] = None,
) -> ProbedProfile:
    prober = HardwareProbe(
        procfs_root=procfs_root,
        sysfs_root=sysfs_root,
        smi_runner=smi_runner,
    )
    return prober.probe(override_gpu=override_gpu, target_context=target_context, model=model)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Probe host GPU and CPU resources for SGLang/OpenCode deployment."
    )
    parser.add_argument(
        "--format",
        choices=["json", "env", "flags"],
        default="json",
        help="Output format: json (default), env, or flags.",
    )
    parser.add_argument(
        "--override-gpu",
        type=str,
        default=None,
        help="Force a specific GPU profile: rtx-5090, rtx-pro-6000, rtx-spark, rtx-4090, rtx-4080, rtx-4070, fallback.",
    )
    parser.add_argument(
        "--target-context",
        type=int,
        default=None,
        help="Requested target context window size (e.g. 262144, 65536).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Query sizing for a specific model family: ornith-1.5-35b, qwen3.8-27b, ornith-1.5-9b, qwen4-35b-a3b.",
    )

    args = parser.parse_args()

    try:
        profile = probe_hardware(
            override_gpu=args.override_gpu,
            target_context=args.target_context,
            model=args.model,
        )
    except Exception as e:
        sys.stderr.write(f"❌ Error probing hardware: {e}\n")
        sys.exit(1)

    if args.format == "json":
        print(json.dumps(profile.to_dict(), indent=2))
    elif args.format == "env":
        print(profile.to_env())
    elif args.format == "flags":
        print(profile.to_flags())


if __name__ == "__main__":
    main()
