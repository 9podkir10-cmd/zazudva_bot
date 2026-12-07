import sqlite3, random, logging, math, threading, os, io, requests, telebot, urllib3
from PIL import Image, ImageDraw, ImageFont

from constants import BOT_TOKEN, DB_PATH, PICS_DIR, FONTS_DIR, REPLY_PROBABILITY
from apihelper import setup_tor, create_requests_session
from messages import GetMessages

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class MarkovGenerator:
    _db_lock = threading.Lock()

    def __init__(self, db_path):
        self.db_path = db_path
        self.thread_local = threading.local()

    def get_connection(self):
        if not hasattr(self.thread_local, 'conn'):
            c = sqlite3.connect(self.db_path, check_same_thread=False, timeout=60)
            for pragma in ("foreign_keys = ON", "journal_mode = WAL"):
                c.execute(f"PRAGMA {pragma}")
            self.thread_local.conn = c
            self.thread_local.cursor = c.cursor()
        return self.thread_local.conn, self.thread_local.cursor

    def cleanup_thread(self):
        conn = getattr(self.thread_local, 'conn', None)
        if conn:
            try: conn.close()
            except Exception: pass
            delattr(self.thread_local, 'conn')

    def get_available_chats(self):
        try:
            _, cur = self.get_connection()
            cur.execute("SELECT chat_id, chat_name, chat_type FROM chats ORDER BY chat_name")
            return cur.fetchall()
        except Exception as e:
            logger.error("get_available_chats failed: %s", e)
            return []

    def get_next_words_with_probs(self, chat_id, w1, w2):
        try:
            _, cur = self.get_connection()
            cur.execute(
                "SELECT t.next_word, t.frequency FROM markov_states s "
                "JOIN markov_transitions t ON t.state_id = s.id "
                "WHERE s.chat_id = ? AND s.word1 = ? AND s.word2 = ?",
                (chat_id, w1, w2))
            rows = cur.fetchall()
            total = sum(f for _, f in rows)
            return [(w, f / total) for w, f in rows] if total > 0 else []
        except Exception as e:
            logger.error("get_next_words_with_probs failed: %s", e)
            return []

    def get_random_start(self, chat_id):
        try:
            _, cur = self.get_connection()
            cur.execute(
                "SELECT word1, word2 FROM markov_states "
                "WHERE chat_id = ? AND word1 = '<s>' AND word2 NOT IN ('<s>', '<eos>') "
                "ORDER BY RANDOM() LIMIT 1", (chat_id,))
            row = cur.fetchone()
            return (row[0], row[1]) if row else (None, None)
        except Exception:
            logger.exception("get_random_start failed for chat %s", chat_id)
            return None, None

    @staticmethod
    def _hyp(words, log_prob, penalty, reason=None):
        n = len(words)
        return (words, log_prob + n * penalty, n, reason)

    def generate_text_beam(self, chat_id, min_words, max_words, beam_size=4, length_penalty=0.6):
        start_w1, start_w2 = self.get_random_start(chat_id)
        if start_w1 is None:
            return None, False
        beam = [([start_w2], start_w1, start_w2, 0.0)]
        natural, truncated = [], []
        while True:
            new_beam = []
            for words, w1, w2, log_prob in beam:
                n = len(words)
                if n >= max_words:
                    if n >= min_words:
                        truncated.append(self._hyp(words, log_prob, length_penalty, 'max_words'))
                    continue
                options = self.get_next_words_with_probs(chat_id, w1, w2)
                if not options:
                    if n >= min_words:
                        truncated.append(self._hyp(words, log_prob, length_penalty, 'dead_end'))
                    continue
                added = False
                for next_word, prob in options:
                    if prob <= 0:
                        continue
                    added = True
                    new_lp = log_prob + math.log(prob)
                    new_words = words + [next_word]
                    if next_word == '<eos>':
                        if n >= min_words:
                            natural.append(self._hyp(words, new_lp, length_penalty))
                    else:
                        new_beam.append((new_words, w2, next_word, new_lp))
                if not added and n >= min_words:
                    truncated.append(self._hyp(words, log_prob, length_penalty, 'no_transitions'))
            new_beam.sort(key=lambda x: x[3] + len(x[0]) * length_penalty, reverse=True)
            beam = new_beam[:beam_size]
            if not beam:
                break
        if natural:
            best = max(natural, key=lambda x: x[1])[0]
            is_natural = True
        elif truncated:
            best = max(truncated, key=lambda x: x[1])[0]
            is_natural = False
            logger.warning("chat %s: no <eos> ending (truncated=%s, reasons=%s)",
                           chat_id, len(truncated),
                           {r: sum(1 for t in truncated if t[3] == r) for r in {t[3] for t in truncated}})
        else:
            return None, False
        text = ' '.join(best)
        if not text:
            return None, False
        logger.info("gen: natural=%s, eos=%s, trunc=%s, best_len=%s",
                    is_natural, len(natural), len(truncated), len(best))
        return text[0].upper() + text[1:], is_natural

    def generate_text_with_length(self, chat_id, min_len=3, max_len=10, attempts=4, beam_size=4, length_penalty=0.7):
        last = None
        for attempt in range(attempts):
            text, is_natural = self.generate_text_beam(chat_id, min_len, max_len, beam_size, length_penalty)
            if not text:
                continue
            n = len(text.split())
            last = text
            if is_natural and min_len <= n <= max_len:
                return text
            logger.debug("attempt %s: natural=%s, len=%s, retry", attempt, is_natural, n)
        return last

    def get_sentence_with_hidden_word(self, chat_id, min_words=5, max_words=12, attempts=6):
        try:
            for attempt in range(attempts):
                full_text, is_natural = self.generate_text_beam(
                    chat_id, min_words, max_words, 4, 0.6)
                if not full_text or not is_natural:
                    logger.debug("get_sentence attempt %s: text=%r, natural=%s",
                                attempt, full_text, is_natural)
                    continue
                words = full_text.split()
                if len(words) < 3:
                    continue
                return (' '.join(words[:-1]) + " ...", words[-1],
                        (words[-3], words[-2], chat_id))
            logger.warning("get_sentence_with_hidden_word: all %s attempts failed for chat %s",
                        attempts, chat_id)
            return None, None, None
        except Exception:
            logger.exception("get_sentence_with_hidden_word failed")
            return None, None, None

    def update_word_frequency(self, chat_id, word1, word2, target_word):
        conn = None
        try:
            with self._db_lock:
                conn, cur = self.get_connection()
                cur.execute(
                    "SELECT id FROM markov_states WHERE chat_id = ? AND word1 = ? AND word2 = ?",
                    (chat_id, word1, word2))
                row = cur.fetchone()
                if not row:
                    cur.execute(
                        "INSERT INTO markov_states (chat_id, word1, word2) VALUES (?, ?, ?)",
                        (chat_id, word1, word2))
                    conn.commit()
                    cur.execute(
                        "SELECT id FROM markov_states WHERE chat_id = ? AND word1 = ? AND word2 = ?",
                        (chat_id, word1, word2))
                    row = cur.fetchone()
                cur.execute(
                    "INSERT INTO markov_transitions (state_id, next_word, frequency) "
                    "VALUES (?, ?, 1) ON CONFLICT(state_id, next_word) DO UPDATE "
                    "SET frequency = frequency + 1",
                    (row[0], target_word))
                conn.commit()
                return True
        except Exception:
            if conn:
                conn.rollback()
            return False


class MemeGenerator:
    ALLOWED_EXT = ('.jpg', '.jpeg')
    _pics_cache = None
    _fonts_cache = None
    _cache_lock = threading.Lock()

    def __init__(self, pics_dir=PICS_DIR):
        self.pics_dir = pics_dir
        os.makedirs(pics_dir, exist_ok=True)

    @classmethod
    def _get_cached(cls, attr, loader):
        val = getattr(cls, attr)
        if val is None:
            with cls._cache_lock:
                val = getattr(cls, attr)
                if val is None:
                    val = loader()
                    if val is not None:
                        setattr(cls, attr, val)
        return val

    def _scan_pics(self):
        try:
            with os.scandir(self.pics_dir) as it:
                return sorted(e.name for e in it if e.is_file() and e.name.lower().endswith(self.ALLOWED_EXT))
        except OSError as e:
            logger.warning(f"Could not read {self.pics_dir}: {e}")
            return None

    def get_pic(self, force_refresh=False):
        if force_refresh:
            with self._cache_lock:
                self.__class__._pics_cache = self._scan_pics() or []
        return list(self._get_cached('_pics_cache', self._scan_pics) or [])

    def refresh_pics(self):
        return self.get_pic(force_refresh=True)

    def get_random_pic(self):
        pics = self.get_pic()
        return random.choice(pics) if pics else None

    def _get_random_font(self, size):
        def _load():
            try:
                with os.scandir(FONTS_DIR) as it:
                    return [e.path for e in it
                            if e.is_file() and e.name.lower().endswith(('.ttf', '.otf'))]
            except OSError as e:
                logger.warning("Not %s: %s", FONTS_DIR, e)
                return []

        paths = list(self._get_cached('_fonts_cache', _load))
        random.shuffle(paths)
        for p in paths:
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
        return ImageFont.load_default()

    @staticmethod
    def wrap_text(text, max_chars_per_line=20):
        words, lines, cur, ln = text.split(), [], [], 0
        for w in words:
            if ln + len(w) + 1 <= max_chars_per_line:
                cur.append(w); ln += len(w) + 1
            else:
                if cur: lines.append(' '.join(cur))
                cur, ln = [w], len(w) + 1
        if cur: lines.append(' '.join(cur))
        if len(lines) > 4:
            lines = lines[:4]
            if len(lines[-1]) > 15: lines[-1] = lines[-1][:15] + "..."
        return lines

    def create_meme(self, text, template_name=None):
        try:
            template_name = template_name or self.get_random_pic()
            if not template_name:
                return None
            with Image.open(os.path.join(self.pics_dir, template_name)) as opened:
                img = opened.copy()
            img.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
            if img.mode in ('RGBA', 'LA', 'P'):
                img = img.convert('RGB')

            pos_type = random.choice(['bottom', 'top', 'center', 'random', 'edge', 'floating'])
            text_style = random.choice(['classic', 'neon', '3d', 'glitch', 'rainbow', 'shadow', 'outline', 'gradient'])
            bg_style = random.choice(['none', 'soft', 'colorful', 'blur', 'frame', 'neon_frame'])

            wc = len(text.split())
            rng = (0.12, 0.18) if wc <= 3 else (0.09, 0.14) if wc <= 6 else (0.06, 0.11)
            font_size = max(25, min(int(img.height * random.uniform(*rng)), 120))
            font = self._get_random_font(font_size)

            lines = self.wrap_text(text, max_chars_per_line=random.randint(12, 25))
            line_height = font_size + random.randint(5, 20)
            total_text_height = len(lines) * line_height
            padding = random.randint(10, 40)

            match pos_type:
                case 'bottom': y_pos = int(img.height - total_text_height - padding * random.uniform(1, 3))
                case 'top': y_pos = int(padding * random.uniform(1, 3))
                case 'center': y_pos = int((img.height - total_text_height) // 2 + random.randint(-30, 30))
                case 'random':
                    max_y = img.height - total_text_height - padding
                    y_pos = random.randint(padding, max_y) if max_y > padding else padding
                case 'edge': y_pos = padding // 2 if random.choice([True, False]) else int(img.height - total_text_height - padding // 2)
                case _: y_pos = None

            if bg_style != 'none' and y_pos is not None:
                img = self._apply_random_bg(img, bg_style, lines, font_size, line_height, y_pos, padding)

            draw = ImageDraw.Draw(img)
            for i, line in enumerate(lines):
                try:
                    bbox = draw.textbbox((0, 0), line, font=font)
                    line_width = bbox[2] - bbox[0]
                except Exception:
                    line_width = len(line) * font_size // 2
                if random.random() < 0.3:
                    right = max(padding, img.width - line_width - padding)
                    x_pos = random.randint(padding, right) if random.random() < 0.5 else random.choice([padding, right])
                    x_pos = max(padding, min(x_pos, img.width - line_width - padding))
                else:
                    x_pos = (img.width - line_width) // 2
                if pos_type == 'floating':
                    max_y_pos = img.height - line_height - padding
                    y_pos_line = random.randint(padding, max_y_pos) if max_y_pos > padding else padding
                else:
                    y_pos_line = int(y_pos + i * line_height)
                y_pos_line = max(0, min(y_pos_line, img.height - line_height))
                self._draw_fancy_text(draw, line, font, int(x_pos), int(y_pos_line), text_style, i)

            if random.random() < 0.25:
                img = self._add_vignette(img) if random.random() < 0.5 else self._add_color_tint(img)
            if img.mode in ('RGBA', 'LA', 'P'):
                img = img.convert('RGB')
            buf = io.BytesIO()
            img.save(buf, format='JPEG', quality=85, optimize=True)
            buf.seek(0)
            return buf
        except Exception as e:
            logger.error(f"Error while creating a meme: {e}")
            return None

    def _apply_random_bg(self, img, style, lines, font_size, line_height, y_pos, padding):
        from PIL import ImageFilter
        total_height = len(lines) * line_height
        x1, y1 = padding, max(0, y_pos - padding)
        x2, y2 = img.width - padding, min(img.height, y_pos + total_height + padding)
        if y2 <= y1 or x2 <= x1:
            return img
        match style:
            case 'soft' | 'colorful':
                cr, ar = ((0, 50), (150, 220)) if style == 'soft' else ((100, 255), (160, 200))
                color = tuple(random.randint(*cr) for _ in range(3))
                overlay = Image.new('RGBA', img.size, (0, 0, 0, 0))
                ImageDraw.Draw(overlay).rectangle([x1, y1, x2, y2], fill=(*color, random.randint(*ar)))
                return Image.alpha_composite(img.convert('RGBA'), overlay)
            case 'blur':
                crop = img.crop((x1, y1, x2, y2))
                img.paste(crop.filter(ImageFilter.GaussianBlur(radius=random.randint(3, 8))), (x1, y1))
                return img
            case 'frame':
                draw = ImageDraw.Draw(img)
                for i in range(random.randint(1, 3)):
                    off = i * 2
                    draw.rectangle([x1 - off, y1 - off, x2 + off, y2 + off],
                                   outline=random.choice(['red', 'blue', 'green', 'yellow', 'cyan', 'magenta']),
                                   width=random.randint(2, 5))
                return img
            case 'neon_frame':
                draw = ImageDraw.Draw(img)
                neon = random.choice([(0, 255, 255), (255, 0, 255), (0, 255, 0), (255, 255, 0)])
                for w in (5, 3, 1):
                    draw.rectangle([x1, y1, x2, y2], outline=neon, width=w)
                return img
            case _: return img

    def _draw_fancy_text(self, draw, line, font, x, y, style, idx):
        colors = [(255, 255, 255), (255, 255, 0), (0, 255, 255), (255, 0, 255), (0, 255, 0), (255, 128, 0)]
        x, y = int(x), int(y)
        match style:
            case 'classic':
                for dx, dy in ((-2, -2), (-2, 2), (2, -2), (2, 2)):
                    draw.text((x + dx, y + dy), line, font=font, fill='black')
                draw.text((x, y), line, font=font, fill='white')
            case 'neon':
                color = random.choice(colors[:3])
                for i in range(3, 0, -1):
                    for dx in range(-i, i + 1, 2):
                        for dy in range(-i, i + 1, 2):
                            if abs(dx) + abs(dy) <= i:
                                draw.text((x + dx, y + dy), line, font=font, fill=(*color, 50 // i))
                draw.text((x, y), line, font=font, fill=color)
            case '3d':
                for depth in range(5, 0, -1):
                    draw.text((x + depth, y + depth), line, font=font, fill=random.choice(colors))
                draw.text((x, y), line, font=font, fill='white')
            case 'glitch':
                for dx, dy, col in ((-3, 0, (255, 0, 0)), (3, 0, (0, 255, 255)), (0, 0, 'white')):
                    draw.text((x + dx, y + dy), line, font=font, fill=col)
            case 'rainbow':
                rainbow = [(255, 0, 0), (255, 165, 0), (255, 255, 0), (0, 255, 0), (0, 0, 255)]
                draw.text((x, y), line, font=font, fill=rainbow[idx % len(rainbow)])
            case 'shadow':
                draw.text((x + 5, y + 5), line, font=font, fill=(128, 128, 128))
                draw.text((x, y), line, font=font, fill='white')
            case 'outline':
                for dx, dy in ((-2, -2), (-2, 2), (2, -2), (2, 2), (-3, 0), (3, 0)):
                    draw.text((x + dx, y + dy), line, font=font, fill='black')
            case 'gradient':
                for i in range(3):
                    v = 200 + i * 15
                    draw.text((x, y + i), line, font=font, fill=(v, v, v))

    @staticmethod
    def _to_rgba(img):
        return img if img.mode == 'RGBA' else img.convert('RGBA')

    def _add_vignette(self, img):
        img = self._to_rgba(img)
        w, h = img.size
        v = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(v)
        half = max(1, min(w, h) // 2)
        for i in range(0, half, 5):
            d.ellipse([i, i, w - i, h - i], fill=(0, 0, 0, int(100 * (1 - i / half))))
        return Image.alpha_composite(img, v)

    def _add_color_tint(self, img):
        img = self._to_rgba(img)
        tint = Image.new('RGBA', img.size, random.choice([
            (255, 200, 200, 50), (200, 255, 200, 50),
            (200, 200, 255, 50), (255, 255, 200, 50)]))
        return Image.alpha_composite(img, tint)


class ZazuBot:
    def __init__(self, token, db_path, pics_dir):
        tor_working, port = setup_tor()
        self.bot = telebot.TeleBot(token)
        self.active_games = {}
        self.bot.session = create_requests_session(tor_working, port)
        self.bot.timeout = 120
        self.db_path = db_path
        self.pics_dir = pics_dir
        self.generators = threading.local()
        self.meme_generators = threading.local()
        self.setup_handlers()

    def get_generator(self):
        if not hasattr(self.generators, 'generator'):
            self.generators.generator = MarkovGenerator(self.db_path)
        return self.generators.generator

    def get_meme_generator(self):
        if not hasattr(self.meme_generators, 'generator'):
            self.meme_generators.generator = MemeGenerator(self.pics_dir)
        return self.meme_generators.generator

    def _chat_id_or_none(self, generator=None):
        chats = (generator or self.get_generator()).get_available_chats()
        return random.choice(chats)[0] if chats else None

    def _send(self, chat_id, text, reply_to=None):
        return self.bot.reply_to(reply_to, text) if reply_to else self.bot.send_message(chat_id, text)

    def _reply_or_none(self, message, generator, **kwargs):
        chat_id = self._chat_id_or_none(generator)
        if chat_id is None:
            self.bot.reply_to(message, GetMessages.NO_CHATS)
            return None
        text = generator.generate_text_with_length(chat_id, **kwargs)
        if not text:
            self.bot.reply_to(message, GetMessages.ZAZU_GENERATION_FAILED)
            return None
        self.bot.reply_to(message, text)
        return text

    def setup_handlers(self):
        @self.bot.message_handler(commands=['start'])
        def msg_start(message):
            try:
                chats = len(self.get_generator().get_available_chats())
                pics = len(self.get_meme_generator().get_pic())
                self.bot.reply_to(message, GetMessages.get_start_message(chats, pics))
            except Exception as e:
                logger.exception(e)
                self.bot.reply_to(message, f"{type(e).__name__}.")

        @self.bot.message_handler(commands=['zazu'])
        def msg_zazu(message):
            try:
                self.bot.send_chat_action(message.chat.id, 'typing')
                generator = self.get_generator()
                self._reply_or_none(message, generator, min_len=3, max_len=10)
            except Exception as e:
                logger.exception(e)
                self.bot.reply_to(message, f"Zazu generation error: {type(e).__name__}.")

        @self.bot.message_handler(commands=['peace'])
        def msg_peace(message):
            try:
                meme = self.get_meme_generator()
                if not meme.get_pic():
                    return self.bot.reply_to(message, GetMessages.NO_TEMPLATES)
                self.bot.send_chat_action(message.chat.id, 'upload_photo')
                generator = self.get_generator()
                chat_id = self._chat_id_or_none(generator)
                if chat_id is None:
                    text = GetMessages.NO_CHATS
                elif not (text := generator.generate_text_with_length(chat_id, min_len=1, max_len=6)):
                    return self.bot.reply_to(message, GetMessages.ZAZU_GENERATION_FAILED)
                self.bot.send_photo(message.chat.id, meme.create_meme(text))
            except requests.exceptions.Timeout:
                self.bot.reply_to(message, GetMessages.EXC_TIMEOUT)
            except requests.exceptions.ConnectionError:
                self.bot.reply_to(message, GetMessages.EXC_CONNECT)
            except Exception as e:
                logger.exception(e)
                self.bot.reply_to(message, GetMessages.PEACE_GENERATION_FAILED)

        @self.bot.message_handler(commands=['game'])
        def msg_game(message):
            try:
                user_id = message.from_user.id
                if user_id in self.active_games:
                    return self.bot.reply_to(message, GetMessages.GAME_ALREADY_ACTIVE)
                generator = self.get_generator()
                chat_id = self._chat_id_or_none(generator)
                if chat_id is None:
                    return self.bot.reply_to(message, GetMessages.NO_CHATS)
                visible_text, hidden_word, context = generator.get_sentence_with_hidden_word(chat_id)
                if not visible_text:
                    return self.bot.reply_to(message, GetMessages.GAME_GENERATION_FAILED)
                self.active_games[user_id] = {
                    'hidden_word': hidden_word.lower(),
                    'context': context,
                    'attempts': 0,
                    'hints_used': 0,
                }
                self.bot.reply_to(message, GetMessages.get_game_message(visible_text))
            except Exception as e:
                logger.exception("Error while starting the game: %s", e)
                self.bot.reply_to(message, f"{type(e).__name__}")

        @self.bot.message_handler(commands=['stopgame'])
        def msg_stopgame(message):
            user_id = message.from_user.id
            if user_id in self.active_games:
                del self.active_games[user_id]
                self.bot.reply_to(message, GetMessages.STOPGAME_TRUE)
            else:
                self.bot.reply_to(message, GetMessages.STOPGAME_FALSE)

        @self.bot.message_handler(commands=['hint'])
        def msg_hint(message):
            game = self.active_games.get(message.from_user.id)
            if game is None:
                return self.bot.reply_to(message, GetMessages.HINT_FALSE)
            if game['hints_used'] >= 1:
                return self.bot.reply_to(message, GetMessages.HINTS_SOLD_OUT)
            game['hints_used'] += 1
            self.bot.reply_to(message, GetMessages.get_hint_message(game['hidden_word']))

        @self.bot.message_handler(func=lambda m: m.text and not m.text.startswith('/') and m.from_user.id in self.active_games)
        def session_game_msg(message):
            user_id = message.from_user.id
            game = self.active_games[user_id]
            guess = message.text.strip().lower()
            hidden = game['hidden_word']
            word1, word2, chat_id = game['context']
            game['attempts'] += 1
            generator = self.get_generator()

            if guess == hidden and generator.update_word_frequency(chat_id, word1, word2, hidden):
                answer = GetMessages.get_session_game_win_message(hidden, word1, word2, game)
            elif game['attempts'] >= 1 and generator.update_word_frequency(chat_id, word1, word2, guess):
                answer = GetMessages.get_session_game_fail_message(hidden, guess)
            else:
                return
            del self.active_games[user_id]
            self.bot.reply_to(message, answer)

        @self.bot.message_handler(func=lambda m: m.text and not m.text.startswith('/') and random.random() < REPLY_PROBABILITY)
        def session_msg(message):
            try:
                generator = self.get_generator()
                chat_id = self._chat_id_or_none(generator)
                if chat_id is None:
                    return
                text = generator.generate_text_with_length(chat_id, min_len=2, max_len=8)
                if text:
                    self.bot.reply_to(message, text)
            except Exception as e:
                logger.exception("Error while replying to a message: %s", e)

    def run(self):
        logger.info("Zazu launched...")
        try:
            self.bot.infinity_polling(timeout=60, long_polling_timeout=60, skip_pending=True)
        except KeyboardInterrupt:
            logger.info("Bot stopped manually.")
        except Exception as e:
            logger.critical("Critical polling error: %s", type(e).__name__)


def main():
    bot = ZazuBot(BOT_TOKEN, DB_PATH, PICS_DIR)
    print(GetMessages.RUN_PROGRAMM)
    bot.run()


if __name__ == "__main__":
    main()