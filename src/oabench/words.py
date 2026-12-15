"""Word lists for the synthetic world. Every name here is made up."""

FIRST_NAMES = [
    "Aino", "Bram", "Carla", "Dario", "Elin", "Femi", "Greta", "Hugo", "Ines", "Jonas",
    "Kira", "Lars", "Maren", "Nico", "Olga", "Pavel", "Quinn", "Rosa", "Sven", "Tilda",
    "Umar", "Vera", "Wim", "Xenia", "Yara", "Zeno", "Alba", "Boris", "Celia", "Dmitri",
    "Edda", "Filip", "Gaia", "Henrik", "Ilse", "Jari", "Katja", "Leon", "Mila", "Noor",
    "Oskar", "Petra", "Rafa", "Sanne", "Tomas", "Ulla", "Viktor", "Wanda", "Yusuf", "Zora",
    "Anouk", "Bruno", "Dana", "Emil", "Frida", "Goran", "Hana", "Ivo", "Jule", "Kai",
]

LAST_NAMES = [
    "Aalto", "Brink", "Castell", "Dorn", "Ekberg", "Falk", "Grau", "Holm", "Ibarra", "Jansen",
    "Kovac", "Lind", "Moreau", "Novak", "Ortega", "Petrov", "Quist", "Rossi", "Sandor", "Thorne",
    "Ulrich", "Varga", "Weiss", "Yilmaz", "Zeller", "Arnaud", "Berg", "Costa", "Dahl", "Engel",
    "Ferro", "Gallo", "Hart", "Iversen", "Jurado", "Keller", "Lopes", "Marek", "Nyberg", "Olsen",
    "Pires", "Ruiz", "Strand", "Toth", "Urban", "Vogel", "Wolff", "Zamora", "Bauer", "Crane",
    "Duval", "Esposito", "Fischer", "Graf", "Haas", "Kern", "Lorenz", "Meier", "Nagel", "Roth",
]

DEPARTMENTS = [
    "Finance", "Legal", "Engineering", "Sales", "Human Resources", "Operations", "Marketing", "Research",
]

TOPICS = {
    "Finance": ["forecast", "invoice run", "audit trail", "cash plan", "cost centre", "tax filing", "ledger close"],
    "Legal": ["contract review", "data protection notice", "licence terms", "claim file", "policy draft", "NDA"],
    "Engineering": ["design review", "release plan", "test report", "incident review", "architecture note"],
    "Sales": ["pipeline review", "pricing sheet", "account plan", "tender response", "renewal list"],
    "Human Resources": ["hiring plan", "onboarding guide", "training record", "role profile", "leave policy"],
    "Operations": ["shift plan", "maintenance log", "supplier review", "stock count", "safety check"],
    "Marketing": ["campaign brief", "event plan", "content calendar", "brand guide", "survey summary"],
    "Research": ["study protocol", "lab notebook", "literature review", "grant proposal", "results summary"],
}

DOC_TYPES = ["Meeting notes", "Report", "Memo", "Plan", "Checklist", "Summary"]

SUBFOLDERS = ["Meetings", "Reports", "Contracts"]

CODENAME_ADJ = [
    "Amber", "Basalt", "Cedar", "Delta", "Ember", "Fjord", "Granite", "Harbor", "Indigo", "Juniper",
    "Kestrel", "Lumen", "Maple", "Nimbus", "Onyx", "Pine", "Quartz", "Raven", "Slate", "Tundra",
    "Umber", "Vale", "Willow", "Zephyr", "Aspen", "Birch", "Cobalt", "Dune", "Echo", "Flint",
]

CODENAME_NOUN = [
    "Falcon", "Bridge", "Lantern", "Compass", "Anchor", "Beacon", "Canyon", "Delta", "Engine", "Forge",
    "Garden", "Harvest", "Island", "Jetty", "Keystone", "Ladder", "Meadow", "Needle", "Orbit", "Prism",
    "Quarry", "River", "Summit", "Tower", "Valley", "Wharf", "Atlas", "Badger", "Comet", "Drift",
]

CODENAME_TAG = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve"]

SUPPLIERS = [
    "Norvik Systems", "Talmar Logistics", "Ostra Components", "Bellgrove Data", "Kessel Works", "Lyra Labs",
    "Marwen Supply", "Quellen Partners", "Ravel Industries", "Sorvane Tech", "Tervo Services", "Ulmar Group",
]

SITES = [
    "Northgate", "Riverside", "Hillcrest", "Eastfield", "Lakeview", "Westbrook", "Stonebridge", "Oakmere",
    "Ashford", "Brightwater", "Clearpoint", "Dunmore",
]

RISK_LEVELS = ["low", "medium", "high", "critical"]

QUARTERS = ["Q1 2027", "Q2 2027", "Q3 2027", "Q4 2027"]

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]

FILLER = [
    "{team} reviewed the {topic} with {person} on {weekday}.",
    "The next step for the {topic} is a short check by {person}.",
    "{person} asked for a second look at the {topic} before the end of the month.",
    "The {topic} for {project} is on track, with two open points.",
    "{team} will share an updated {topic} after the next meeting.",
    "Open points from the last {topic} are listed below and owned by {person}.",
    "{person} noted that the {topic} still needs input from {team}.",
    "The group agreed to keep the current {topic} for {project} until the review.",
    "A draft of the {topic} is in this folder; comments go to {person}.",
    "{team} found no blocking issue in the {topic}.",
    "The {topic} was moved to {weekday} because {person} was away.",
    "{project} depends on the {topic}, so {team} tracks it every week.",
]
