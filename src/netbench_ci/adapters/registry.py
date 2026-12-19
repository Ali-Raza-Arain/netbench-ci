"""Backends by name (ADAPTER_SPEC § 2). In-tree only; no plugin entry points in 0.x."""

from netbench_ci.adapters.base import Adapter
from netbench_ci.adapters.bpf_test_run import BpfTestRunAdapter
from netbench_ci.adapters.lab_veth import LabVethAdapter
from netbench_ci.errors import InputError

_REGISTRY: dict[str, type[Adapter]] = {
    BpfTestRunAdapter.info.name: BpfTestRunAdapter,
    LabVethAdapter.info.name: LabVethAdapter,
}


def available() -> list[str]:
    """Names of every registered backend, sorted."""
    return sorted(_REGISTRY)


def get_adapter(name: str) -> Adapter:
    """Create the adapter registered as ``name``.

    Raises:
        InputError: no backend has that name (FR-EXT-003). The hint lists the names.
    """
    adapter_class = _REGISTRY.get(name)
    if adapter_class is None:
        raise InputError(
            f"unknown backend {name!r}", hint=f"available backends: {', '.join(available())}"
        )
    return adapter_class()
