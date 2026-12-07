"""Spot path, URL, code and email patterns in candidate guidance."""

import re

URL = re.compile(r"\b(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>\"`']+", re.IGNORECASE)
EMAIL_LOCAL = r"[\w.!#$%&'*+/=?^_`{|}~+-]"
EMAIL = re.compile(rf"(?<!{EMAIL_LOCAL}){EMAIL_LOCAL}+@[\w-]+(?:\.[\w-]+)+")
PATH = re.compile(
	r"(?<!\w)[a-zA-Z]:[/\\]"
	# Prose pairs such as "and/or" or "read/write" have two bare segments; a path is rooted, home-relative or deeper.
	r"|(?<![\w.~+-])(?:~|\.{1,2})[/\\][\w.~+-]+"
	# A lone "/name" is a slash command, not a path.
	r"|(?<![\w.~+-])[/\\][\w.~+-]+[/\\][\w.~+-]+"
	r"|(?<![\w.~+-])[\w.~+-]+(?:[/\\][\w.~+-]+){2,}"
	# A trailing dot after single-letter initials belongs to an abbreviation.
	r"|(?<![\w.-])(?![a-zA-Z](?:\.[a-zA-Z])+\.(?!\w))[\w.-]+\.[a-zA-Z]{1,5}(?![\w-]|\.\w)"
)



def findings(text: str) -> list[str]:

	without_urls, urls = URL.subn(" ", text)
	without_addresses, emails = EMAIL.subn(" ", without_urls)
	found = []

	if PATH.search(without_addresses):
		found.append("path")

	if urls:
		found.append("url")

	if "```" in text or any(line.rstrip().endswith((";", "{")) for line in text.splitlines()):
		found.append("code")

	if emails:
		found.append("email")

	return found
