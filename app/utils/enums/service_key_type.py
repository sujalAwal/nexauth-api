from enum import Enum


class ServiceKeyType(str, Enum):
    PUBLIC = "public"
    PRIVATE = "private"
