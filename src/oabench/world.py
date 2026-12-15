"""The permission world: users, groups, folders and documents with their access entries."""

from dataclasses import dataclass, field

from . import words
from .acl import EVERYONE, Ace, Directory, effective
from .rng import stream

SIZES = {
    "1k": {"documents": 1_000, "users": 40},
    "10k": {"documents": 10_000, "users": 200},
    "100k": {"documents": 100_000, "users": 1_000},
    "1m": {"documents": 1_000_000, "users": 5_000},
}

DOCS_PER_PROJECT = 100
CONTRACTOR_SHARE = 0.05

# Where documents go: share of all documents.
COMPANY_SHARE = 0.02
PUBLIC_SHARE = 0.05
# Inside a project: subfolder -> weight.
PROJECT_FOLDERS = {"Meetings": 30, "Reports": 30, "Contracts": 20, "Confidential": 10, "": 10}

# Own entries on a document, per profile: kind -> share of documents.
# "engine" has no Read deny, because Hyland OpenArch accepts no deny entry except deny Write and the inheritance
# block. "full" keeps deny entries, for sources that apply them.
PROFILES = {
    "engine": {"allow_user": 0.08, "user_list": 0.04, "restricted": 0.03},
    "full": {"allow_user": 0.08, "deny_user": 0.04, "restricted": 0.03},
}


def slug(text: str) -> str:
    return text.lower().replace(" ", "-")


@dataclass(slots=True)
class User:
    name: str
    display: str
    department: str
    contractor: bool


@dataclass(slots=True)
class Node:
    id: str
    parent: str | None
    path: str
    aces: list[Ace]
    inherit: bool
    readers: frozenset[int] = frozenset()


@dataclass(slots=True)
class Project:
    codename: str
    department: str
    owner: str
    group: str
    folder: str  # node id of the project folder
    documents: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Document:
    node: Node
    name: str
    project: str | None  # codename, or None for company and public documents
    department: str
    doc_type: str
    topic: str
    author: str
    acl_kind: str  # "inherited" or a key of PROFILES[profile]


@dataclass(slots=True)
class World:
    seed: int
    size: str
    profile: str
    users: list[User]
    groups: dict[str, list[str]]
    directory: Directory
    folders: list[Node]
    projects: list[Project]
    documents: list[Document]

    def node_by_id(self) -> dict[str, Node]:
        out = {f.id: f for f in self.folders}
        out.update((d.node.id, d.node) for d in self.documents)
        return out


def _users(seed: int, count: int) -> list[User]:
    rng = stream(seed, "users")
    pairs = [(f, l) for f in words.FIRST_NAMES for l in words.LAST_NAMES]
    rng.shuffle(pairs)
    while len(pairs) < count:
        pairs += pairs
    users, seen = [], {}
    for i in range(count):
        first, last = pairs[i]
        base = f"{first.lower()}.{last.lower()}"
        n = seen.get(base, 0) + 1
        seen[base] = n
        name = base if n == 1 else f"{base}{n}"
        dept = words.DEPARTMENTS[i % len(words.DEPARTMENTS)]
        users.append(User(name, f"{first} {last}", dept, contractor=False))
    for i in rng.sample(range(count), max(1, round(count * CONTRACTOR_SHARE))):
        users[i].contractor = True
    return users


def _groups(seed: int, users: list[User]) -> dict[str, list[str]]:
    rng = stream(seed, "groups")
    groups: dict[str, list[str]] = {"all-staff": [], "contractors": []}
    for dept in words.DEPARTMENTS:
        staff = [u for u in users if u.department == dept and not u.contractor]
        teams = max(2, len(staff) // 12)
        dept_group = f"dept-{slug(dept)}"
        groups[dept_group] = []
        groups["all-staff"].append(f"group:{dept_group}")
        for t in range(teams):
            team = f"team-{slug(dept)}-{t + 1}"
            groups[team] = [f"user:{u.name}" for u in staff[t::teams]]
            groups[dept_group].append(f"group:{team}")
        groups[f"leads-{slug(dept)}"] = [f"user:{u.name}" for u in rng.sample(staff, min(2, len(staff)))]
    groups["contractors"] = [f"user:{u.name}" for u in users if u.contractor]
    return groups


def _codenames(seed: int, count: int) -> list[str]:
    rng = stream(seed, "codenames")
    names = [f"{a} {n} {t}" for a in words.CODENAME_ADJ for n in words.CODENAME_NOUN for t in words.CODENAME_TAG]
    if count > len(names):
        raise ValueError(f"at most {len(names)} projects")
    return rng.sample(names, count)


def build(seed: int, size: str, profile: str = "engine") -> World:
    spec = SIZES[size]
    kinds = PROFILES[profile]
    users = _users(seed, spec["users"])
    groups = _groups(seed, users)
    rng = stream(seed, "tree")

    folders: list[Node] = []

    def folder(parent: Node | None, name: str, aces: list[Ace], inherit: bool) -> Node:
        path = "/" + name if parent is None or parent.path == "/" else f"{parent.path}/{name}"
        node = Node(f"f{len(folders):06d}", parent.id if parent else None, path if name else "/", aces, inherit)
        folders.append(node)
        return node

    root = folder(None, "", [Ace("group:all-staff", "allow")], inherit=False)
    company = folder(root, "Company", [], inherit=True)
    publics, project_roots = {}, {}
    for dept in words.DEPARTMENTS:
        d = folder(root, dept, [Ace(f"group:dept-{slug(dept)}", "allow")], inherit=False)
        publics[dept] = folder(d, "Public", [Ace(EVERYONE, "allow")], inherit=False)
        project_roots[dept] = folder(d, "Projects", [], inherit=True)

    by_dept = {d: [u for u in users if u.department == d and not u.contractor] for d in words.DEPARTMENTS}
    n_projects = max(1, spec["documents"] // DOCS_PER_PROJECT)
    projects: list[Project] = []
    project_folders: dict[str, dict[str, Node]] = {}
    for i, codename in enumerate(_codenames(seed, n_projects)):
        dept = words.DEPARTMENTS[i % len(words.DEPARTMENTS)]
        owner = rng.choice(by_dept[dept])
        group = f"proj-{slug(codename)}"
        others = [u for u in users if u.department != dept]
        members = {f"user:{owner.name}"} | {f"user:{u.name}" for u in rng.sample(others, min(len(others), rng.randint(2, 6)))}
        if rng.random() < 0.3:
            team = rng.choice(sorted(g for g in groups if g.startswith("team-")))
            members.add(f"group:{team}")
        groups[group] = sorted(members)
        p = folder(project_roots[dept], codename, [Ace(f"group:{group}", "allow")], inherit=True)
        subs = {"": p}
        for sub in words.SUBFOLDERS:
            if sub == "Contracts" and profile == "full":
                subs[sub] = folder(p, sub, [Ace("group:contractors", "deny")], inherit=True)
            elif sub == "Contracts":  # same intent without a deny: staff of the department, its leads, the owner
                subs[sub] = folder(p, sub, [Ace(f"group:dept-{slug(dept)}", "allow"),
                                            Ace(f"group:leads-{slug(dept)}", "allow"),
                                            Ace(f"user:{owner.name}", "allow")], inherit=False)
            else:
                subs[sub] = folder(p, sub, [], inherit=True)
        subs["Confidential"] = folder(
            p, "Confidential",
            [Ace(f"group:leads-{slug(dept)}", "allow"), Ace(f"user:{owner.name}", "allow")], inherit=False)
        projects.append(Project(codename, dept, owner.name, group, p.id))
        project_folders[codename] = subs

    directory = Directory([u.name for u in users], groups)
    by_id = {f.id: f for f in folders}
    for f in folders:  # parents are created before children
        parent = by_id[f.parent].readers if f.parent else frozenset()
        f.readers = effective(directory, parent, f.aces, f.inherit)

    documents = _documents(seed, spec["documents"], users, groups, directory, company, publics, projects,
                           project_folders, kinds)
    return World(seed, size, profile, users, groups, directory, folders, projects, documents)


def _documents(seed, count, users, groups, directory, company, publics, projects, project_folders,
               kinds) -> list[Document]:
    rng = stream(seed, "documents")
    sub_names = list(PROJECT_FOLDERS)
    sub_weights = list(PROJECT_FOLDERS.values())
    n_company = round(count * COMPANY_SHARE)
    n_public = round(count * PUBLIC_SHARE)
    teams = sorted(g for g in groups if g.startswith("team-"))
    docs: list[Document] = []
    used_names: set[tuple[str, str]] = set()

    for i in range(count):
        if i < n_company:
            parent, project, dept = company, None, rng.choice(words.DEPARTMENTS)
        elif i < n_company + n_public:
            dept = words.DEPARTMENTS[i % len(words.DEPARTMENTS)]
            parent, project = publics[dept], None
        else:
            project = projects[i % len(projects)]
            dept = project.department
            parent = project_folders[project.codename][rng.choices(sub_names, sub_weights)[0]]
        doc_type = rng.choice(words.DOC_TYPES)
        topic = rng.choice(words.TOPICS[dept])
        author = rng.choice(users).name
        about = project.codename if project else dept
        base = f"{doc_type} - {about} - {topic}"
        name, n = f"{base}.txt", 1
        while (parent.id, name) in used_names:
            n += 1
            name = f"{base} {n}.txt"
        used_names.add((parent.id, name))

        kind, aces, inherit = "inherited", [], True
        r, edge = rng.random(), 0.0
        for k, share in kinds.items():
            edge += share
            if r < edge:
                kind = k
                break
        if kind == "allow_user":
            aces = [Ace(f"user:{rng.choice(users).name}", "allow")]
        elif kind == "deny_user":
            readers = sorted(parent.readers)
            if readers:
                aces = [Ace(f"user:{users[rng.choice(readers)].name}", "deny")]
            else:
                kind = "inherited"
        elif kind == "user_list":
            readers = sorted(parent.readers)
            if readers:
                picked = sorted(rng.sample(readers, min(len(readers), rng.randint(3, 8))))
                aces = [Ace(f"user:{users[j].name}", "allow") for j in picked]
                inherit = False
            else:
                kind = "inherited"
        elif kind == "restricted":
            aces = [Ace(f"user:{author}", "allow"), Ace(f"group:{rng.choice(teams)}", "allow")]
            inherit = False

        node = Node(f"d{i:07d}", parent.id, f"{parent.path}/{name}", aces, inherit)
        node.readers = effective(directory, parent.readers, aces, inherit)
        docs.append(Document(node, name, project.codename if project else None, dept, doc_type, topic, author, kind))
        if project:
            project.documents.append(node.id)
    return docs
