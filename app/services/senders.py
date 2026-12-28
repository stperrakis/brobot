"""Read and compare sender addresses."""
import re
from email.utils import parseaddr


def address_of(sender: str) -> str:
    """Also handles unquoted names such as `Dupont, Jean <jean@x.fr>`, which parseaddr rejects."""
    in_brackets = re.findall(r"<([^<>\s]+@[^<>\s]+)>", sender)
    return (in_brackets[-1] if in_brackets else parseaddr(sender)[1]).lower()


def is_protected_sender(sender: str, protected: list[str]) -> bool:
    """Entries are full addresses, or domains (which also cover their subdomains)."""
    address = address_of(sender)
    domain = address.rsplit("@", 1)[-1]
    for entry in (p.strip().lower().lstrip("@") for p in protected):
        if entry and (address == entry or domain == entry or domain.endswith("." + entry)):
            return True
    return False
