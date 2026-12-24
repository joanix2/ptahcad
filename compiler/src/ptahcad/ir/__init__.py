"""System IR: components with typed interfaces, mates and derived kinematics (ADR-014)."""

from ptahcad.ir.model import (
    IR_FORMAT_VERSION,
    Assembly,
    ComponentDef,
    Instance,
    InstanceHandle,
    InterfaceDef,
    InterfaceKind,
    InterfaceRef,
    Mate,
    MateKind,
    PoseResult,
    Relation,
    RigidBody,
    SystemModel,
)
from ptahcad.ir.quantity import DimensionError, Quantity, deg, mm, q
from ptahcad.ir.transform import FLIP, Transform

__all__ = [
    "FLIP",
    "IR_FORMAT_VERSION",
    "Assembly",
    "ComponentDef",
    "DimensionError",
    "Instance",
    "InstanceHandle",
    "InterfaceDef",
    "InterfaceKind",
    "InterfaceRef",
    "Mate",
    "MateKind",
    "PoseResult",
    "Quantity",
    "Relation",
    "RigidBody",
    "SystemModel",
    "Transform",
    "deg",
    "mm",
    "q",
]
