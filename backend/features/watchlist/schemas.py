from typing import Optional

from pydantic import BaseModel
from shared.assets.types import AssetType


class WatchCreate(BaseModel):
    type: AssetType
    code: str
    name: Optional[str] = None
