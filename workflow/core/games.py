"""
workflow/core/games.py

Canonical game context mapping for ClipHavoc.
Maps video titles / descriptions / keywords to canonical game names,
platform hashtags, default glossary entries, and concise LLM spelling/context hints.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class GameContext:
    canonical_name: str
    badge: str
    hashtags: List[str]
    llm_hint: str
    glossary: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return {
            "canonical_name": self.canonical_name,
            "badge": self.badge,
            "hashtags": list(self.hashtags),
            "llm_hint": self.llm_hint,
            "glossary": dict(self.glossary),
        }


_GAME_DEFINITIONS: List[Tuple[Tuple[str, ...], GameContext]] = [
    (
        ("vice city", "leonida", "lucia", "jason", "gta 6", "gta vi", "gtavi", "gta6"),
        GameContext(
            canonical_name="GTA 6",
            badge="GTA 6",
            hashtags=["#GTA6", "#ViceCity", "#Leonida", "#Gaming", "#Shorts"],
            llm_hint=(
                "Game is GTA 6 set in Vice City and Leonida; main protagonists are Jason and Lucia. "
                "Common Hinglish gaming terms: police, NPC, car, mission, realistic, ambulance, ladies, gun, shot."
            ),
            glossary={
                "white city": "Vice City",
                "wise city": "Vice City",
                "vice city": "Vice City",
                "vercetti": "Vercetti",
                "leonida": "Leonida",
                "leonardo": "Leonida",
                "lucia": "Lucia",
                "jason": "Jason",
                "gta 6": "GTA 6",
                "gta vi": "GTA VI",
            },
        ),
    ),
    (
        ("gta 5", "gta v", "gtav", "gta5", "los santos", "san andreas", "trevor", "franklin", "michael", "gta rp"),
        GameContext(
            canonical_name="GTA 5",
            badge="GTA 5",
            hashtags=["#GTA5", "#GTAV", "#GTARP", "#Gaming", "#Shorts"],
            llm_hint=(
                "Game is GTA 5 (Los Santos / San Andreas / GTA RP). "
                "Common Hinglish terms: police, NPC, car, garage, mechanic, revive, hacker, stream."
            ),
            glossary={
                "los santos": "Los Santos",
                "san andreas": "San Andreas",
                "gta 5": "GTA 5",
                "gta v": "GTA V",
            },
        ),
    ),
    (
        ("bgmi", "battlegrounds mobile india", "pubg", "erangel", "miramar", "livik"),
        GameContext(
            canonical_name="BGMI",
            badge="BGMI",
            hashtags=["#BGMI", "#BGMIIndia", "#PUBGMobile", "#Gaming", "#Shorts"],
            llm_hint=(
                "Game is BGMI (Battlegrounds Mobile India). "
                "Common terms: clutch, revive, squad, zone, knock, finish, hacker, AWM, M416, Erangel, Livik."
            ),
            glossary={
                "bgmi": "BGMI",
                "erangel": "Erangel",
                "livik": "Livik",
                "miramar": "Miramar",
                "awm": "AWM",
            },
        ),
    ),
    (
        ("free fire", "freefire", "booyah", "garena", "alok", "chrono"),
        GameContext(
            canonical_name="Free Fire",
            badge="FREE FIRE",
            hashtags=["#FreeFire", "#FreeFireIndia", "#Booyah", "#Gaming", "#Shorts"],
            llm_hint=(
                "Game is Garena Free Fire. "
                "Common terms: headshot, one tap, gloo wall, booyah, clutch, revive, squad, rank, diamond."
            ),
            glossary={
                "free fire": "Free Fire",
                "booyah": "Booyah",
                "gloo wall": "Gloo Wall",
            },
        ),
    ),
    (
        ("valorant", "valo", "jett", "reyna", "sage", "vandal", "phantom", "radiant"),
        GameContext(
            canonical_name="Valorant",
            badge="VALORANT",
            hashtags=["#Valorant", "#ValorantClips", "#Clutch", "#Gaming", "#Shorts"],
            llm_hint=(
                "Game is Valorant tactical shooter. "
                "Common terms: ace, clutch, spike, vandal, phantom, operator, ult, eco, radiant, Jett, Reyna."
            ),
            glossary={
                "valorant": "Valorant",
                "vandal": "Vandal",
                "radiant": "Radiant",
            },
        ),
    ),
    (
        ("minecraft", "creeper", "nether", "enderman", "herobrine", "smp"),
        GameContext(
            canonical_name="Minecraft",
            badge="MINECRAFT",
            hashtags=["#Minecraft", "#MinecraftShorts", "#SMP", "#Gaming", "#Shorts"],
            llm_hint=(
                "Game is Minecraft survival/SMP. "
                "Common terms: creeper, nether, diamond, villager, ender dragon, redstone, bedrock, clutch."
            ),
            glossary={
                "minecraft": "Minecraft",
                "creeper": "Creeper",
                "redstone": "Redstone",
                "nether": "Nether",
            },
        ),
    ),
    (
        ("elden ring", "malenia", "tarnished", "shadow of the erdtree", "radahn"),
        GameContext(
            canonical_name="Elden Ring",
            badge="ELDEN RING",
            hashtags=["#EldenRing", "#FromSoftware", "#BossFight", "#Gaming", "#Shorts"],
            llm_hint=(
                "Game is Elden Ring action RPG. "
                "Common terms: boss, dodge, parry, rune, flask, tarnished, Malenia, Radahn, Erdtree."
            ),
            glossary={
                "elden ring": "Elden Ring",
                "malenia": "Malenia",
                "radahn": "Radahn",
                "tarnished": "Tarnished",
            },
        ),
    ),
    (
        ("gta", "grand theft auto"),
        GameContext(
            canonical_name="GTA 6",
            badge="GTA 6",
            hashtags=["#GTA", "#GTA6", "#Gaming", "#Shorts", "#Viral"],
            llm_hint=(
                "Game is Grand Theft Auto (GTA / Vice City / Leonida). "
                "Common Hinglish terms: police, NPC, car, mission, realistic, ambulance, gun, shot."
            ),
            glossary={
                "gta": "GTA",
                "vice city": "Vice City",
                "leonida": "Leonida",
                "jason": "Jason",
                "lucia": "Lucia",
            },
        ),
    ),
]


def detect_game_context(
    title: str = "",
    description: str = "",
    fallback_game: str = "GTA 6",
) -> GameContext:
    """
    Detect canonical game metadata, hashtags, glossary, and LLM context hint
    from video title/description keywords.
    """
    haystack = f"{title or ''} {description or ''}".lower()

    for keywords, ctx in _GAME_DEFINITIONS:
        if any(kw in haystack for kw in keywords):
            return ctx

    # Check if fallback_game itself matches any known definition
    fb_low = (fallback_game or "").strip().lower()
    if fb_low:
        for keywords, ctx in _GAME_DEFINITIONS:
            if fb_low == ctx.canonical_name.lower() or any(kw in fb_low for kw in keywords):
                return ctx

    clean_fb = (fallback_game or "Gaming").strip() or "Gaming"
    tag = "#" + "".join(ch for ch in clean_fb if ch.isalnum())
    return GameContext(
        canonical_name=clean_fb,
        badge=clean_fb.upper(),
        hashtags=[tag if len(tag) > 1 else "#Gaming", "#Gaming", "#Shorts", "#Viral"],
        llm_hint=f"Game context: {clean_fb}. Preserve Hinglish speech naturally and keep gaming loanwords in English.",
        glossary={},
    )
