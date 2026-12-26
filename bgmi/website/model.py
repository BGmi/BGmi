from operator import attrgetter
from typing import List, Optional, Set, Tuple

import pydantic
from pydantic import BaseModel, field_validator

from bgmi.lib.constants import BANGUMI_UPDATE_TIME


class Episode(BaseModel):
    model_config = pydantic.ConfigDict(from_attributes=True)

    title: str
    download: str
    episode: int = 0
    episode_count: int = 1
    is_batch: bool = False
    time: int = 0
    subtitle_group: Optional[str] = None
    name: str = ""

    @property
    def is_single_episode(self) -> bool:
        return not self.is_batch and self.episode > 0 and self.episode_count == 1

    @property
    def covered_episodes(self) -> Set[int]:
        if self.episode > 0 and self.episode_count >= 1:
            return set(range(self.episode, self.episode + self.episode_count))
        return set()

    @staticmethod
    def remove_duplicated_bangumi(result: List["Episode"]) -> List["Episode"]:
        ret = []
        seen: Set[Tuple[int, int, bool]] = set()
        for i in result:
            key = (i.episode, i.episode_count, i.is_batch)
            if key not in seen:
                seen.add(key)
                ret.append(i)

        return ret

    def contains_any_words(self, keywords: List[str]) -> bool:
        """Keywords should be converted to low case after passed to this function."""
        title = self.title.lower()
        return any(t in title for t in keywords)


class SubtitleGroup(BaseModel):
    id: str
    name: str


class WebsiteBangumi(BaseModel):
    id: str
    update_day: str = "Unknown"
    name: str = ""
    status: int = 0
    subtitle_group: List[SubtitleGroup] = []
    cover: str = ""
    episodes: List[Episode] = []

    @property
    def max_episode(self) -> int:
        return max(self.episodes, key=attrgetter("episode")).episode

    @field_validator("update_day")
    def validate_update_time(cls, v: str) -> str:  # noqa: N805
        assert v in BANGUMI_UPDATE_TIME, f"update time can be only one of {BANGUMI_UPDATE_TIME}"
        return v
