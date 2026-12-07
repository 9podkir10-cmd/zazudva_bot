# Zazudva - telegram bot based on beam search using Markov chain n-grams

<img src="image.png" alt="terminal view" width="600" />

## Table of Contents

* [Usage](#usage)
* [1. How to export?](#1-how-to-export)
* [2. Zazudva - how it works?](#2-zazudva---how-it-works)
    * [2.1 Architecture](#21-architecture)
    * [2.2 Text generation](#22-text-generation-markovgenerator)
        * [Beam search conditions](#beam-search-conditions)
        * [Natural vs truncated](#natural-vs-truncated)
        * [Retry loop](#retry-loop--generate_text_with_length)
        * [Generation parameters](#generation-parameters-per-call-in-zazu2py)
    * [2.3 How images are composed](#23-how-images-are-composed-memegenerator)
    * [2.4 Commands](#24-commands)
    * [2.5 How the game works](#25-how-the-game-works)
* [3. Dictionary](#3-dictionary)
    * [3.1 Pipeline](#31-pipeline)
    * [3.2 Database schema](#32-database-schema)
    * [3.3 Boundary markers](#33-boundary-markers)
    * [3.4 N-gram vocabulary](#34-n-gram-vocabulary-ngram_size--1)
    * [3.5 Tunable parameters](#35-tunable-parameters)
* [4. Tor / proxy setup](#4-tor--proxy-setup)
* [Project structure](#project-structure---customize-it-to-your-own-needs)
* [License](#license)

## Usage

```Shell
# 1. Clone the repository
git clone https://github.com/9podkir10-cmd/zazudva_bot.git
cd zazudva_bot

# 2. Create virtual environment
python -m venv .venv
.venv\Scripts\activate         # Windows
# source .venv/bin/activate    # Linux/macOS

# 3. Install requirements
pip install -r requirements.txt

# 4. Export chat history data/result.json

# 5. Create a database
python dict.py

# 6. Make sure you filled out constants.py (BOT_TOKEN)

# 7. Run program
python zazu2.py
```

## 1. How to export?

1. **Telegram Desktop** -> **Your chat options (⋮)** → **Export chat history** -> **JSON** (Machine-readable JSON)
2. Then, move `result.json` to `data/result.json` and run `dict.py` It will create a `markov_chat.db`

## 2. Zazudva - how it works?

### 2.1 Architecture

`ZazuBot` is the entry point. It builds three pieces:

* **`MarkovGenerator`** — reads the database, produces text.
* **`MemeGenerator`** — reads templates from `PICS_DIR`, composes images with Pillow.
* **Handlers** — registered via `telebot`.

Both generators are stored in `threading.local()`, so each polling thread gets its own instance. SQLite connections are per-thread (`check_same_thread=False`, `journal_mode = WAL`), which allows concurrent reads while writes remain serialised by `MarkovGenerator._db_lock`.

### 2.2 Text generation (`MarkovGenerator`)

The database gives, for each state `(w1, w2)`, a distribution over the next token

```
P(next | w1, w2) = frequency(state, next) / Σ frequency(state, *)
```

#### Beam search conditions

A naive sample walk would wander randomly and often truncate. Instead `generate_text_beam` performs **beam search** with:

* `beam_size` — number of hypotheses kept alive at each step (default 4);
* `length_penalty` — per-word bonus/penalty applied to the accumulated log-likelihood.

Each hypothesis is a 4-tuple `(words, w1, w2, log_prob)`:

* `words` — the visible text, `list[str]` without markers;
* `(w1, w2)` — the current context used to query the next-word distribution;
* `log_prob` — accumulated `Σ log P(token_i | prev two tokens)` (always ≤ 0).

At every step, for each active hypothesis:

1. If `len(words) ≥ max_words`, push to `truncated` (reason `max_words`) and stop expanding.
2. Otherwise query `get_next_words_with_probs(chat_id, w1, w2)`:
   * empty result → push to `truncated` (reason `dead_end`);
   * otherwise for each `(next_word, prob)` with `prob > 0`:
     * update `log_prob' = log_prob + log(prob)`;
     * if `next_word == '<eos>'(end of sequence)` and length `≥ min_words` → push to `natural`;
     * else append to `new_beam` with new context `(w2, next_word)`.

Candidates in `new_beam` are ranked by:

```
score(hypothesis) = log_prob + len(words) · length_penalty
```

and truncated to `beam_size`. The loop ends when `new_beam` is empty.

#### Natural vs truncated

Two buckets:

* **`natural`** — hypotheses that reached `<eos>`. These are native sentence endings.
* **`truncated`** — cut by `max_words` or the graph dead-ended (no outgoing transitions, all `prob ≤ 0`).

Selection order:

1. If `natural` is non-empty → take the one with the highest score.
2. Else if `truncated` is non-empty → take the highest-scoring truncated hypothesis and log a warning.
3. Else → `None`.

The `is_natural` flag is returned **together with** the text (not stored as an attribute) — this avoids race conditions when multiple threads generate simultaneously.

#### Retry loop — `generate_text_with_length`

Because starting states are chosen at random and 40–75% of them may lead to short or truncated sentences (depending on the corpus), the wrapper retries:

```Python
for attempt in range(attempts):
    text, is_natural = generate_text_beam(chat_id, min_len, max_len, ...)
    if text and is_natural and min_len <= len(text.split()) <= max_len:
        return text
return last_attempted_text
```

With `attempts = 4` the bot rarely emits a truncated line — usually it finds a natural ending within the first 1–2 attempts.

#### Generation parameters per call in `zazu2.py`

| Parameter        | Default | Range in practice | Effect                                            |
| :--------------- | :------ | :---------------- | :------------------------------------------------ |
| `beam_size`      | `4`     | 1–10              | Wider search = more diversity, but slower         |
| `length_penalty` | `0.7`   | 0.0–2.0           | Higher → longer texts; lower → shorter            |
| `attempts`       | `4`     | 1–10              | Higher → fewer truncated outputs, more DB queries |
| `min_len`        | `3`     | 1–10              | Hard floor on output length (`/zazu`: 3)          |
| `max_len`        | `10`    | 3–25              | Hard ceiling on output length (`/zazu`: 10)       |

### 2.3 How images are composed (`MemeGenerator`)

Uses **Pillow** (`PIL`). Pipeline:

1. Pick a random `.jpg` / `.jpeg` from `PICS_DIR` (list cached class-wide in `_pics_cache`, refresh via `refresh_pics()`).
2. `thumbnail((1024, 1024), LANCZOS)` — cap size, keep aspect ratio, memory-friendly.
3. Convert to `RGB` if the source has alpha.
4. Roll the random style knobs:
   * **position**: `top` / `bottom` / `center` / `random` / `edge` / `floating`;
   * **text style**: `classic`, `neon`, `3d`, `glitch`, `rainbow`, `shadow`, `outline`, `gradient`;
   * **background**: `none`, `soft`, `colorful`, `blur`, `frame`, `neon_frame`;
   * **font**: any `.ttf`/`.otf` from `FONTS_DIR` (paths cached in `_fonts_cache`).
5. **Size fitting**: font size starts from a fraction of image height based on word count (12–18% for short texts, 6–11% for long), clamped to `[25, 120]`.
6. **Wrapping**: `wrap_text` splits by character count (12–25 chars per line, ≤ 4 lines). Words are never split.
7. **Drawing**: each line is placed via one of the styles in `_draw_fancy_text`. Padding and jitter add variety.
8. **Post-processing**: 25% chance of vignette or colour tint.
9. **Encode** as JPEG (`quality=85`, `optimize=True`) into `io.BytesIO` and return the buffer.

The two font/cache lookups use the same `_get_cached` helper with a class-level lock.

### 2.4 Commands

| Command     | What it does                                                                                   |
| :---------- | :--------------------------------------------------------------------------------------------- |
| `/start`    | Greeting + statistics: number of chats in the DB, number of images in `PICS_DIR`               |
| `/zazu`     | Generate a text (3–10 words) and reply                                                         |
| `/peace`    | Generate a short text (1–6 words) and compose a meme from a random image                       |
| `/game`     | Start a guessing game: the bot shows a sentence with the last word hidden; the user guesses it |
| `/stopgame` | Abort the current game for the caller                                                          |
| `/hint`     | Show a hint for the hidden word (once per game)                                                |
| any message | With `REPLY_PROBABILITY`, reply with a generated text                                          |

### 2.5 How the game works

1. `/game` calls `get_sentence_with_hidden_word`, which uses `generate_text_beam` with `min_words=5, max_words=12`.
2. The last word of the generated text becomes the *hidden word*. The visible part is `"w1 w2 … w_{n-1} ..."`.
3. Context for learning is `(words[-3], words[-2], chat_id)` — the two tokens immediately before the hidden word.
4. The player's guess is treated as **the most probable continuation** in their view, not merely as an answer to a quiz. Every guess calls `update_word_frequency(chat_id, words[-3], words[-2], guess)`:
   * **If the guess equals the hidden word** — the existing transition `(words[-3], words[-2]) → hidden_word` gets its frequency incremented. The bot reinforces the connection it already knew.
   * **If the guess differs** — a new transition `(words[-3], words[-2]) → guess` is created with `frequency = 1`. The bot learns a brand-new link it didn't have before and can use it **immediately** in the very next generation — if that context `(words[-3], words[-2])` happens to come up again and the new word wins the beam search.
5. Both outcomes therefore modify the model: the win path strengthens a known edge, the loss path inserts a new one. There is no `success` flag any more — the outcome is expressed purely by **which word** was written into the chain.
6. Only one attempt is allowed per game (you can customize it); use `/stopgame` to abandon earlier. `hints_used` limits `/hint` to one per game.

This means the game is not a "guess the word" quiz in the strict sense — it is a **feedback channel** for the Markov graph. A lucky guess grows the probability mass on an already-likely edge; an unlucky guess adds a new edge that the model will now start considering. Over many games the chain slowly drifts toward whatever the players collectively consider plausible continuations.

## 3. Dictionary

### 3.1 Pipeline

1. Load `result.json`.
2. **Group consecutive messages from the same author** if the gap between them is ≤ `time_gap` seconds. This reconstructs multi-message turns as single utterances.
3. **Tokenize** the concatenated text — by words (`ngram_size = 1`) or by longest-match phrases (`ngram_size > 1`).
4. **Build the chain**:
   * a *state* is an ordered pair of adjacent tokens `(word1, word2)`;
   * a *transition* is the next token and its frequency from that state.
5. **Persist to SQLite** with the schema below.

### 3.2 Database schema

```SQL
CREATE TABLE chats (
    chat_id     BIGINT PRIMARY KEY,
    chat_name   VARCHAR(255),
    chat_type   VARCHAR(50),
    settings    JSON DEFAULT '{}',
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE markov_states (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     BIGINT NOT NULL,
    word1       VARCHAR(255) NOT NULL,
    word2       VARCHAR(255) NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(chat_id, word1, word2),
    FOREIGN KEY (chat_id) REFERENCES chats(chat_id) ON DELETE CASCADE
);

CREATE TABLE markov_transitions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    state_id    INTEGER NOT NULL,
    next_word   VARCHAR(255) NOT NULL,
    frequency   INTEGER DEFAULT 1,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(state_id, next_word),
    FOREIGN KEY (state_id) REFERENCES markov_states(id) ON DELETE CASCADE
);
```

Indexes created by `dict.py`:

```SQL
idx_markov_states_chat_id        ON markov_states(chat_id)
idx_markov_states_words          ON markov_states(word1, word2)
idx_markov_transitions_state_id  ON markov_transitions(state_id)
idx_states_chat_w1w2             ON markov_states(chat_id, word1, word2)
```

The last index is critical: it accelerates the hot query in `get_next_words_with_probs` (a `JOIN` filtered by `(chat_id, word1, word2)`).

### 3.3 Boundary markers

Every utterance is wrapped before building transitions:

```
['<s>'] + tokens + ['<eos>']
```

`<s>` marks "sentence start", `<eos>` marks "sentence end". Because of this, generation can begin at `<s>` and finish at `<eos>` rather than stopping at an arbitrary word.

For an utterance of N tokens, the algorithm emits `N + 1` transitions: `('<s>', t1) → t2`, `(t1, t2) → t3`, …, `(tN-1, tN) → <eos>`.

### 3.4 N-gram vocabulary (`ngram_size > 1`)

When `ngram_size > 1`:

1. All sequences of length 2…N are counted across the whole corpus.
2. Sequences with frequency `≥ min_freq` are added to `ngram_vocab`.
3. `tokenize()` performs **longest-match** tokenization: at each position it tries lengths N, N-1, …, 2; the first candidate found in `ngram_vocab` becomes a single token. Otherwise the current word is emitted as-is.

This lets the model treat stable collocations ("i don't know", "what the hell") as atomic units — outputs sound less "word-by-word" but the vocabulary is smaller and more literal.

### 3.5 Tunable parameters

| Parameter    | Default | Effect                                                                                                                                  |
| :----------- | :------ | :-------------------------------------------------------------------------------------------------------------------------------------- |
| `time_gap`   | `30`    | Max gap (seconds) between messages from the same author to be merged into one utterance. Larger → longer "sentences" but less diversity |
| `ngram_size` | `1`     | `1` — single words; `2+` — longest-match N-grams. Larger → more coherent but less flexible                                              |
| `min_freq`   | `2`     | Minimum N-gram frequency for inclusion in `ngram_vocab` (only used when `ngram_size > 1`)                                               |

## 4. Tor / proxy setup

Only needed if `api.telegram.org` is blocked by your ISP or you want the bot's traffic to leave from a non-datacenter IP.

**Not needed** for a normal home laptop or VPS that can reach Telegram directly — Tor will just slow polling down and some exit nodes are blocked by Telegram itself, causing timeouts.

If you do need it:

1. Install Tor and find where SOCKS5 proxy listens on (by default `127.0.0.1:{port}`).
2. `apihelper.create_requests_session` should set:
   ```Python
    session.proxies = {
        'http': f'socks5h://127.0.0.1:{port}',
        'https': f'socks5h://127.0.0.1:{port}'
    }
   ```
3. Increase `self.bot.timeout` in `ZazuBot.__init__` to **300–600 seconds** — Tor is slow.

`apihelper.py` interface expected by `zazu2.py`:

```Python
def setup_tor():
    """Return (tor_working: bool, port: int)."""

def create_requests_session(tor_working, port):
    """Return a requests.Session, with or without proxy."""
```

If Tor is not used — just don't do anything: if `tor_working` is false, `apihelper` will use a direct connection, `setup_tor` can return `(False, 0)`, and `create_requests_session` returns a vanilla session.

## Project structure - customize it to your own needs

```
.
├── dict.py                  # build in the database from JSON
├── zazu2.py                 # Telegram bot (MarkovGenerator + MemeGenerator + ZazuBot)
├── constants.py             # BOT_TOKEN, DB_PATH, PICS_DIR, FONTS_DIR, REPLY_PROBABILITY
├── messages.py              # GetMessages — user-facing strings
├── apihelper.py             # setup_tor / create_requests_session
├── requirements.txt
├── data/
│   └── result.json          # Telegram chat export
├── pics/                    # meme templates (.jpg / .jpeg)
├── fonts/                   # fonts (.ttf / .otf)
└── markov_chat.db           # SQLite database (created by dict.py)
```

## License

Zazudva\_bot is released under the **MIT** license. See `LICENSE` for details.

The project processes personal chat exports. Ensure you have the right to handle that data. The bot by itself never sends any content to third parties — everything stays local.
