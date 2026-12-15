"""Permission model of the benchmark.

A node (folder or document) has a list of access entries and an inherit flag. An entry names a principal
(`user:<name>`, `group:<name>` or `EVERYONE`) and an access (`allow` or `deny`). Groups can contain users and
other groups.

Rule: walk from the node up to the root. The closest level with an entry that matches the user decides. At one
level, deny wins over allow. A node with inherit set to false stops the walk. No matching entry means no access.

Every loader must make its source give the same result as this rule, and check it on a sample.
"""

from dataclasses import dataclass, field

EVERYONE = "EVERYONE"


@dataclass(slots=True)
class Ace:
    principal: str
    access: str  # "allow" or "deny"

    def to_json(self) -> dict:
        return {"principal": self.principal, "access": self.access}


@dataclass(slots=True)
class Directory:
    """Users and groups, with group membership resolved to user indexes."""

    users: list[str]
    group_members: dict[str, list[str]]  # group name -> members ("user:x" or "group:y")
    _index: dict[str, int] = field(default_factory=dict)
    _cache: dict[str, frozenset[int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._index = {u: i for i, u in enumerate(self.users)}

    def user_index(self, name: str) -> int:
        return self._index[name]

    def group_users(self, group: str, _path: tuple[str, ...] = ()) -> frozenset[int]:
        if group in self._cache:
            return self._cache[group]
        if group in _path:
            raise ValueError(f"group cycle: {' -> '.join(_path + (group,))}")
        out: set[int] = set()
        for m in self.group_members[group]:
            kind, name = m.split(":", 1)
            if kind == "user":
                out.add(self._index[name])
            else:
                out |= self.group_users(name, _path + (group,))
        result = frozenset(out)
        self._cache[group] = result
        return result

    def principal_users(self, principal: str) -> frozenset[int]:
        if principal == EVERYONE:
            return frozenset(range(len(self.users)))
        kind, name = principal.split(":", 1)
        if kind == "user":
            return frozenset([self._index[name]])
        return self.group_users(name)

    def principals_of(self, user: str) -> set[str]:
        """Every principal that matches the user: the user, each group that contains it (also through nesting),
        and EVERYONE."""
        i = self._index[user]
        out = {f"user:{user}", EVERYONE}
        out.update(f"group:{g}" for g in self.group_members if i in self.group_users(g))
        return out


def effective(directory: Directory, parent: frozenset[int], aces: list[Ace], inherit: bool) -> frozenset[int]:
    """Readers of a node, from the readers of its parent. Same rule as the module docstring, computed top-down."""
    base = parent if inherit else frozenset()
    if not aces:
        return base
    mentioned: set[int] = set()
    denied: set[int] = set()
    for ace in aces:
        users = directory.principal_users(ace.principal)
        mentioned |= users
        if ace.access == "deny":
            denied |= users
    return frozenset((base - mentioned) | (mentioned - denied))


def may_read(chain: list[tuple[list[Ace], bool]], principals: set[str]) -> bool:
    """The rule applied directly: `chain` lists (entries, inherit) from the node up to the root."""
    for aces, inherit in chain:
        hits = [a.access for a in aces if a.principal in principals]
        if hits:
            return "deny" not in hits
        if not inherit:
            return False
    return False
