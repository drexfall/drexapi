"""Languages the catalog carries: BCP-47 code -> (English name, own name)."""

LANGUAGES: dict[str, tuple[str, str]] = {
	# Indian languages first: home rows list them in this order.
	"hi": ("Hindi", "हिन्दी"),
	"bn": ("Bengali", "বাংলা"),
	"ta": ("Tamil", "தமிழ்"),
	"te": ("Telugu", "తెలుగు"),
	"mr": ("Marathi", "मराठी"),
	"ml": ("Malayalam", "മലയാളം"),
	"kn": ("Kannada", "ಕನ್ನಡ"),
	"gu": ("Gujarati", "ગુજરાતી"),
	"pa": ("Punjabi", "ਪੰਜਾਬੀ"),
	"or": ("Odia", "ଓଡ଼ିଆ"),
	"as": ("Assamese", "অসমীয়া"),
	"ur": ("Urdu", "اردو"),
	"sa": ("Sanskrit", "संस्कृतम्"),
	"pi": ("Pali", "Pāli"),
	# Then the rest of the world.
	"en": ("English", "English"),
	"fr": ("French", "Français"),
	"de": ("German", "Deutsch"),
	"es": ("Spanish", "Español"),
	"it": ("Italian", "Italiano"),
	"pt": ("Portuguese", "Português"),
	"nl": ("Dutch", "Nederlands"),
	"fi": ("Finnish", "Suomi"),
	"sv": ("Swedish", "Svenska"),
	"da": ("Danish", "Dansk"),
	"no": ("Norwegian", "Norsk"),
	"hu": ("Hungarian", "Magyar"),
	"pl": ("Polish", "Polski"),
	"el": ("Greek", "Ελληνικά"),
	"la": ("Latin", "Latina"),
	"ca": ("Catalan", "Català"),
	"eo": ("Esperanto", "Esperanto"),
	"ru": ("Russian", "Русский"),
	"zh": ("Chinese", "中文"),
	"ja": ("Japanese", "日本語"),
	"fa": ("Persian", "فارسی"),
}

INDIAN = {"hi", "bn", "ta", "te", "mr", "ml", "kn", "gu", "pa", "or", "as", "ur", "sa", "pi"}
RTL = {"ur", "fa", "ar", "he"}


def name(code: str) -> str:
	return LANGUAGES.get(code, (code, code))[0]


def codes_matching(q: str) -> list[str]:
	"""Language codes whose English or own name starts with q ("beng", "বাংলা")."""
	q = q.strip().lower()
	if len(q) < 3:
		return []
	return [c for c, (en, own) in LANGUAGES.items() if en.lower().startswith(q) or own.lower().startswith(q)]
