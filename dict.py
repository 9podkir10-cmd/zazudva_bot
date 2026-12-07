import json
import sqlite3
import re
import logging
from datetime import datetime
from pathlib import Path
from collections import Counter

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class TelegramChatConverter:
    def __init__(self, json_path, db_path='markov_chat.db', time_gap=30, ngram_size=1, min_freq=2):
        self.json_path = Path(json_path)
        self.db_path = db_path
        self.time_gap = time_gap
        self.ngram_size = max(1, int(ngram_size))
        self.min_freq = max(1, int(min_freq))
        self.ngram_vocab = set()
        self.conn = None
        self.cursor = None
        logger.info("Init: ngram_size=%s, min_freq=%s", self.ngram_size, self.min_freq)

    def connect_db(self):
        self.conn = sqlite3.connect(self.db_path)
        self.cursor = self.conn.cursor()
        self.cursor.execute("PRAGMA foreign_keys = ON")
        for sql in (
            """CREATE TABLE IF NOT EXISTS chats (
                chat_id BIGINT PRIMARY KEY, chat_name VARCHAR(255), chat_type VARCHAR(50),
                settings JSON DEFAULT '{}',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
            """CREATE TABLE IF NOT EXISTS markov_states (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id BIGINT NOT NULL, word1 VARCHAR(255) NOT NULL, word2 VARCHAR(255) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(chat_id, word1, word2),
                FOREIGN KEY (chat_id) REFERENCES chats(chat_id) ON DELETE CASCADE)""",
            """CREATE TABLE IF NOT EXISTS markov_transitions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                state_id INTEGER NOT NULL, next_word VARCHAR(255) NOT NULL,
                frequency INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(state_id, next_word),
                FOREIGN KEY (state_id) REFERENCES markov_states(id) ON DELETE CASCADE)""",
            "CREATE INDEX IF NOT EXISTS idx_markov_states_chat_id ON markov_states(chat_id)",
            "CREATE INDEX IF NOT EXISTS idx_markov_states_words ON markov_states(word1, word2)",
            "CREATE INDEX IF NOT EXISTS idx_markov_transitions_state_id ON markov_transitions(state_id)",
            "CREATE INDEX IF NOT EXISTS idx_states_chat_w1w2 ON markov_states(chat_id, word1, word2)",
        ):
            self.cursor.execute(sql)
        self.conn.commit()
        logger.info("Database and indexes have been created successfully")

    def load_json(self):
        with open(self.json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        logger.info("JSON uploaded: %s meassages", len(data.get('messages', [])))
        return data

    def save_chat_info(self, chat_data):
        self.cursor.execute(
            "INSERT OR REPLACE INTO chats (chat_id, chat_name, chat_type, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (chat_data.get('id'), chat_data.get('name', ''), chat_data.get('type', '')))
        self.conn.commit()

    @staticmethod
    def extract_text_from_message(message):
        if message.get('type') != 'message':
            return ""
        entities = message.get('text_entities', [])
        if entities:
            return ' '.join(e.get('text', '') for e in entities if e.get('type') == 'plain')
        return message.get('text', '')

    def group_messages_by_user(self, messages):
        grouped = []
        for message in messages:
            if message.get('type') != 'message' or message.get('from') == "зазудва":
                continue
            msg_text = self.extract_text_from_message(message)
            if not msg_text:
                continue
            msg_date = datetime.fromisoformat(message['date'].replace('Z', '+00:00'))
            msg_from = message.get('from', 'Unknown')
            entry = (msg_date, msg_text, message.get('id'))
            if grouped and grouped[-1]['user'] == msg_from and \
                    (msg_date - grouped[-1]['end_date']).total_seconds() <= self.time_gap:
                grouped[-1]['messages'].append(entry)
                grouped[-1]['end_date'] = msg_date
            else:
                grouped.append({'user': msg_from, 'messages': [entry], 'end_date': msg_date})
        logger.info("Grouped %s message sequences", len(grouped))
        return grouped

    def build_ngram_vocabulary(self, grouped_messages):
        if self.ngram_size <= 1:
            return
        counts = Counter()
        for group in grouped_messages:
            words = re.findall(r'\b\w+\b', ' '.join(m[1] for m in group['messages']).lower())
            for size in range(2, self.ngram_size + 1):
                for i in range(len(words) - size + 1):
                    counts[' '.join(words[i:i + size])] += 1
        self.ngram_vocab = {ng for ng, c in counts.items() if c >= self.min_freq}
        logger.info("Found %s fixed phrases", len(self.ngram_vocab))

    def tokenize(self, text):
        words = re.findall(r'\b\w+\b', text.lower())
        if self.ngram_size <= 1 or not self.ngram_vocab:
            return words
        tokens, i = [], 0
        while i < len(words):
            for length in range(min(self.ngram_size, len(words) - i), 1, -1):
                candidate = ' '.join(words[i:i + length])
                if candidate in self.ngram_vocab:
                    tokens.append(candidate)
                    i += length
                    break
            else:
                tokens.append(words[i])
                i += 1
        return tokens

    def _get_state_id(self, chat_id, w1, w2):
        self.cursor.execute(
            "INSERT INTO markov_states (chat_id, word1, word2, last_seen) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(chat_id, word1, word2) DO UPDATE SET last_seen = CURRENT_TIMESTAMP "
            "RETURNING id", (chat_id, w1, w2))
        row = self.cursor.fetchone()
        if row:
            return row[0]
        self.cursor.execute(
            "SELECT id FROM markov_states WHERE chat_id = ? AND word1 = ? AND word2 = ?",
            (chat_id, w1, w2))
        return self.cursor.fetchone()[0]

    def process_grouped_messages(self, chat_id, grouped_messages):
        total = 0
        for group in grouped_messages:
            tokens = self.tokenize(' '.join(m[1] for m in group['messages']))
            if not tokens:
                continue
            seq = ['<s>'] + tokens + ['<eos>']
            for i in range(len(seq) - 2):
                state_id = self._get_state_id(chat_id, seq[i], seq[i + 1])
                self.cursor.execute(
                    "INSERT INTO markov_transitions (state_id, next_word, frequency, last_seen) "
                    "VALUES (?, ?, 1, CURRENT_TIMESTAMP) "
                    "ON CONFLICT(state_id, next_word) DO UPDATE SET "
                    "frequency = frequency + 1, last_seen = CURRENT_TIMESTAMP",
                    (state_id, seq[i + 2]))
                total += 1
        self.conn.commit()
        logger.info("Processed %s transitions", total)

    def convert(self):
        try:
            self.connect_db()
            data = self.load_json()
            self.save_chat_info(data)
            grouped = self.group_messages_by_user(data.get('messages', []))
            self.build_ngram_vocabulary(grouped)
            self.process_grouped_messages(data.get('id'), grouped)
            logger.info("Conversion successfully completed!")
        except Exception as e:
            logger.error("Error during conversion: %s", e)
            if self.conn:
                self.conn.rollback()
            raise
        finally:
            if self.conn:
                self.conn.close()


def main():
    TelegramChatConverter(r"data/result.json", "markov_chat.db", time_gap=30, ngram_size=1).convert()


if __name__ == "__main__":
    main()