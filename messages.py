# messages.py

class GetMessages:
    ZAZU_GENERATION_FAILED = "🤔 Brain fried... Try again!"
    PEACE_GENERATION_FAILED = "Failed to create a meme. Please try again."
    
    EXC_TIMEOUT = "⏱️ Request timed out. Please try again."
    EXC_CONNECT = "🔌 Connection error. Please try again."
    
    NO_CHATS = "No chats available for the game."
    NO_TEMPLATES = "No templates available to create memes."
    
    GAME_ALREADY_ACTIVE = "You're already in a game! Guess the word or end it with /stopgame"
    GAME_GENERATION_FAILED = "Failed to generate a riddle. Please try again!"
    
    STOPGAME_TRUE = "Game stopped. Start a new one with /game"
    STOPGAME_FALSE = "You don't have an active game. Start one with /game"
    
    HINT_FALSE = "You don't have an active game. Start one with /game"
    HINTS_SOLD_OUT = "No hints left! Try to guess or start a new game"
    
    RUN_PROGRAMM = """
     ███████╗ █████╗ ███████╗██╗   ██╗
     ╚══███╔╝██╔══██╗╚══███╔╝██║   ██║
       ███╔╝ ███████║  ███╔╝ ██║   ██║
      ███╔╝  ██╔══██║ ███╔╝  ██║   ██║
     ███████╗██║  ██║███████╗╚██████╔╝
     ╚══════╝╚═╝  ╚═╝╚══════╝ ╚═════╝ 

    Commands: /start, /zazu, /peace, /game
    Press Ctrl+C to stop
"""
    
    @staticmethod
    def get_start_message(chats: int, pics: int) -> str:
        return f"""Hey there!

I'm in {chats} chats!
I know {pics} memes, dammit..

🎯 Available commands:
/start - show this info
/zazu - generate text
/peace - generate a random meme
/game - train the bot

crazy audit
collect ive audit
mind less audit

v1.02 @zazudva_bot"""

    @staticmethod
    def get_game_message(visible_text: str) -> str:
        return f"""Finish the sentence (with one word):

{visible_text}


💡 You have 1 attempt!
💡 Use /hint for a clue"""
    
    @staticmethod
    def get_hint_message(hidden: str) -> str:
        return f"🔍 Hint: {len(hidden)} letters, starts with '{hidden[0].upper()}'"
    
    @staticmethod
    def get_session_game_win_message(hidden: str, word1: str, word2: str, game: dict) -> str:
        return f"""🎉 CORRECT! 🎉

The word "{hidden}" fits perfectly!

🧠 Zazu remembered: "{word1} {word2}" -> "{hidden}"

📊 Attempts: {game['attempts']}
💡 Hints used: {game['hints_used']}

Start a new game: /game"""

    @staticmethod
    def get_session_game_fail_message(hidden: str, guess: str) -> str:
        return f"""😔 Game over

The correct answer was: "{hidden}"

🧠 Zazu remembered "{guess}"!

Start a new game: /game"""