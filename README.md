# 🃏 Magic Inventory

Desktop app to manage a **Magic: The Gathering** collection, build decks and analyse them.
Built with Python, Qt (PySide6) and SQLite, using live card data from Scryfall.

🚧 Personal learning project, under active development.

![Deck analyzer with recommended changes](docs/screenshots/analyzer.webp)

## ✨ Features

**📦 Collection**
- Search any card and pick its exact printing, foil or not
- Several named collections, plus wishlists that don't count as owned
- Filters by rarity, color, type, edition, finish, price and copies
- Import and export lists as `.txt` or `.csv`, with the errors marked by line

**💶 Prices**
- EUR and USD prices from Scryfall, normal and foil, refreshed daily
- Price history and total collection value

**🧙 Decks**
- Commander, Standard, Pioneer, Modern, Legacy, Vintage and Pauper, with format validation
- List, visual and stats views (mana curve, colors, card types)
- Cards you're missing, what they cost, and a shopping list to export
- Commander Bracket estimate

**📊 Deck analyzer**
- 0–100 score based on lands, color sources, card roles and mana curve
- Color sources calculated with hypergeometric probability (Frank Karsten's method)
- Recommended changes, comparing the deck with public Archidekt decks of the same commander
- "Check a card": should this card go in the deck, and what could it replace?

**❤️ Life counter**
- 2 to 6 players, commander damage (partners included), poison and other counters
- Undo, animated dice and random starting player; the game is saved automatically

| Collection | Deck |
|---|---|
| ![Collection](docs/screenshots/collection.webp) | ![Deck, visual view](docs/screenshots/deck.webp) |

![Life counter](docs/screenshots/life-counter.webp)

## 🚀 Getting started

Requires Python 3 (developed with 3.13).

```bash
git clone https://github.com/JOSEMALEON/MagicInventory.git
cd MagicInventory
pip install -r requirements.txt
python main.py
```

The SQLite database is created the first time you open the app. On that first run it also downloads
mana symbols and card lists in the background, so the deck analyzer takes a minute or two to be ready.

### Portable Windows executable

Run in Git Bash, with PyInstaller installed (`pip install pyinstaller`):

```bash
python -m PyInstaller --noconfirm --onefile --windowed --name MagicInventory \
  --icon assets/app_icon.ico \
  --add-data "src/ui/styles.qss;src/ui" --add-data "assets;assets" main.py
```

The result is `dist/MagicInventory.exe`, which runs without installing Python.

## 🧱 Architecture

| Folder | Role |
|---|---|
| `src/ui/` | Qt interface: pages, dialogs and charts drawn with QPainter |
| `services/` | Application logic: decks, analysis, recommendations, prices, lists |
| `database/` | SQLite access and migrations |
| `api/` | Scryfall and Archidekt clients, with request throttling |
| `models/` | Cards and decks |

The interface talks to `services/`, not directly to the APIs. Network and slow disk work runs in a
thread pool so the window never freezes, and images and card lists are cached on disk.

## 🗺️ Roadmap

- Combo detection with Commander Spellbook
- Draw probabilities and sample hands
- Match statistics per deck
- AI assistant to explain card interactions
- JSON export

## 🙏 Credits

- Card data, prices and images: [Scryfall](https://scryfall.com)
- Public decks: [Archidekt](https://archidekt.com)

Magic Inventory is unofficial Fan Content permitted under the
[Fan Content Policy](https://company.wizards.com/fancontentpolicy). Not approved/endorsed by Wizards.
Portions of the materials used are property of Wizards of the Coast. ©Wizards of the Coast LLC.

## 👨‍💻 Author

**José Manuel León** · [Portfolio](https://josemaleon.github.io/) · [GitHub](https://github.com/JOSEMALEON)
