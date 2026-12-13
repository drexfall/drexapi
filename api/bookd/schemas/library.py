from pydantic import Field

from api.bookd.schemas.base import CamelModel


class LibraryGenre(CamelModel):
	slug: str
	name: str
	# books in it that the reader can open here
	count: int


class LibraryLanguage(CamelModel):
	code: str
	name: str
	own_name: str
	count: int


class LibraryOptions(CamelModel):
	"""GET /library/options: what the welcome questions offer."""
	genres: list[LibraryGenre]
	languages: list[LibraryLanguage]


class LibraryPrefs(CamelModel):
	"""GET / PUT /me/library-prefs. genres are slugs ("science-fiction") in the order picked;
	pinned are Library row ids, pinned first at the top. set_at is null until the member answers
	the welcome questions or changes them in Settings."""
	genres: list[str]
	languages: list[str]
	pinned: list[str]
	set_at: str | None


class LibraryPrefsIn(CamelModel):
	"""PUT /me/library-prefs: only the fields given change."""
	genres: list[str] | None = Field(default=None, max_length=40)
	languages: list[str] | None = Field(default=None, max_length=40)
	pinned: list[str] | None = Field(default=None, max_length=40)
