"""对象存储（原件/归档对象键/回读校验）——02 §6.3。

ArtifactStore：MinIO 薄封装（put/get/exists；bucket 自动创建）。
"""

from backend.core.infrastructure.minio.client import (
    ORIGINALS_BUCKET,
    ArtifactStore,
    blob_key_for,
    read_original,
)

__all__ = ["ORIGINALS_BUCKET", "ArtifactStore", "blob_key_for", "read_original"]
