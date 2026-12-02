"""
    AUDIO PONG PLAYER: play pong blindfolded, with your voice and headphones.

    RUN (start the host first, and plug in headphones before starting):
      python pong-audio-player-no-aubio.py p1     you, left paddle
      python pong-audio-player-no-aubio.py p2     a second player, right paddle
      python pong-audio-player-no-aubio.py bot    a computer opponent on the right paddle
    Across computers on one network, add: --host_ip HOST_IP --player_ip YOUR_IP

    PLAY
      At start, hum a comfortable note when asked. That is your middle note.
      Hum higher than it: paddle goes up. Hum lower: paddle goes down. Silence: paddle stays.
      Say: play, pause, easy, hard, insane, big paddle, hello, score, level, calibrate, help.
      Typing the same words works too (for debugging), and so do raw messages like "setlevel 2".

    LISTEN
      ball beep   pitch = ball height (high = top). Faster and louder = closer to you.
                  A clean beep is coming toward you, a buzzy one is going away.
      "tss"       the ball is level with your paddle: stay there to hit it.
      ticks       your paddle is moving. Their pitch = its height, on the same scale as the ball.
      events      chirps for walls, hits and misses. A voice says the score, level, power ups and hi.
"""
import pyaudio
import argparse
import time
import re
import queue
import subprocess
import threading
import numpy as np
import speech_recognition as sr
from pythonosc import osc_server, dispatcher, udp_client

parser = argparse.ArgumentParser(description='Audio pong player')
parser.add_argument('mode', choices=['p1', 'p2', 'bot'])
parser.add_argument('--host_ip', type=str, default="127.0.0.1")
parser.add_argument('--host_port', type=int, required=False)
parser.add_argument('--player_ip', type=str, default="127.0.0.1")
parser.add_argument('--player_port', type=int, required=False)
parser.add_argument('--debug', action='store_true', help='print mic pitch and volume')
args = parser.parse_args()
mode, host_ip, player_ip, debug = args.mode, args.host_ip, args.player_ip, args.debug
MY_NUMBER = 1 if mode == 'p1' else 2
host_port = args.host_port or (5005 if MY_NUMBER == 1 else 5006)
player_port = args.player_port or (5007 if MY_NUMBER == 1 else 5008)

# BOT: moves its paddle toward the ball at a limited speed, so it can miss.
BOT_SPEED = 2.5    # px per frame: lower = easier bot, higher = harder

if mode == 'bot':
    bot = udp_client.SimpleUDPClient(host_ip, host_port)
    bot_y = 225

    def bot_on_ball(address, x, y):
        global bot_y
        bot_y += min(max(y - bot_y, -BOT_SPEED), BOT_SPEED)
        bot.send_message("/setpaddle", int(max(bot_y, 1)))    # the host ignores 0

    bot_answered = []
    bot_dispatcher = dispatcher.Dispatcher()
    bot_dispatcher.map("/ball", bot_on_ball)
    bot_dispatcher.map("/hi", lambda address, *args: bot.send_message("/hi", 0))    # says hi back
    bot_dispatcher.map("/game", lambda address, *args: bot_answered.append(1))
    bot_server = osc_server.BlockingOSCUDPServer((player_ip, player_port), bot_dispatcher)
    bot_server.timeout = 1
    print("> bot: waiting for the host...")
    while not bot_answered:
        bot.send_message("/connect", player_ip)
        bot_server.handle_request()    # waits up to 1 s for the host to answer
    print("> bot is playing as p2")
    bot_server.serve_forever()

# SETTINGS: tune the game here
# -------------------------------------#
MID_HZ = 180          # your middle hum note in Hz. "calibrate" sets it from your voice
DEAD_ZONE = 1.1       # a hum within 10% of the middle note does not move the paddle
QUIET = 0.01          # mic volume below this is silence: raise it in a noisy room
PADDLE_SPEED = 240    # px per second while humming (the same as the host's keyboard)
LOW_PITCH, HIGH_PITCH = 150, 2400    # ball beep Hz with the ball at the bottom, at the top
FASTEST, SLOWEST = 0.1, 0.5          # seconds between ball beeps: ball at my paddle, at the far paddle
LOUDEST, QUIETEST = 0.6, 0.03        # ball beep volume: ball at my paddle, at the far paddle
EVENT_VOLUME = 0.4
SPEECH_RATE = 150     # words per minute
# -------------------------------------#

SAMPLE_RATE = 44100
MY_X = 50 if MY_NUMBER == 1 else 750
LEVEL_NAMES = {1: "easy", 2: "hard", 3: "insane"}
INTRO = "Say play to start, then hum high to move up, or low to move down. Say help for more."
HELP = "Say play, pause, easy, hard, insane, big paddle, hello, score, level, or calibrate."
TSS = np.random.uniform(-1, 1, 1323) * np.linspace(1, 0, 1323) * 0.35    # 0.03 s of noise

# Event sounds: lists of (start Hz, end Hz, seconds)
SOUNDS = {
    "bounce_top":    [(2000, 1000, 0.06)],                  # high chirp: ball hit the top wall
    "bounce_bottom": [(150, 450, 0.06)],                    # low chirp: ball hit the bottom wall
    "my_hit":        [(660, 660, 0.05), (990, 990, 0.1)],   # "ba-ding": you hit the ball
    "opponent_hit":  [(700, 350, 0.08)],                    # falling thunk: opponent hit the ball
    "i_missed":      [(300, 80, 0.4)],                      # long slide down: you missed
    "they_missed":   [(600, 1500, 0.3)],                    # slide up: opponent missed
}

# Game state, kept up to date by the messages from the host
game_state = 0       # 0 = menu or paused, 1 = playing
level = 1
ball_x, ball_y = 400, 225
my_paddle_y = 225
my_score = their_score = 0
powerup = 0          # 0 = none, 1 or 2 = that player is frozen, 3 or 4 = p1 or p2 may use a big paddle
big_paddle = False   # my big paddle is on
connected = False
hums = []            # recent hum pitches, for calibrating
speech = None        # the "say" voice that is talking now
talked_at = 0        # when the computer last talked
last_said = ""       # what it said
beeped_until = 0     # when the current event sound ends

def y_to_pitch(y):
    """Higher on screen = higher pitch."""
    y = min(max(y, 0), 450)
    return LOW_PITCH * (HIGH_PITCH / LOW_PITCH) ** ((450 - y) / 450)

def lined_up():
    """The ball is level with my paddle. The host hits within 25 px, or 100 px with a big paddle."""
    return abs(ball_y - my_paddle_y) < (100 if big_paddle else 25)

def talking():
    return speech is not None and speech.poll() is None

def from_speakers(pitch):
    """Over speakers the mic hears the game: skip voice, events, and the ball and paddle pitches."""
    if talking() or time.time() < beeped_until:
        return True
    if game_state != 1:
        return False
    return any(abs(pitch / y_to_pitch(y) - 1) < 0.08 for y in (ball_y, my_paddle_y))

def make_note(start_hz, end_hz, seconds, volume):
    """A beep that slides from start_hz to end_hz."""
    n = int(SAMPLE_RATE * seconds)
    note = np.sin(2 * np.pi * np.cumsum(np.linspace(start_hz, end_hz, n)) / SAMPLE_RATE) * volume
    fade = min(220, n // 2)    # 5 ms fade in and out, so no clicks
    note[:fade] *= np.linspace(0, 1, fade)
    note[n - fade:] *= np.linspace(1, 0, fade)
    return note

event_queue = queue.Queue()    # event sounds and speech play in order

def play(name):
    print("> sound: " + name)
    event_queue.put(np.concatenate([make_note(a, b, s, EVENT_VOLUME) for a, b, s in SOUNDS[name]]).astype(np.float32))

def speak(text):
    event_queue.put(text)

def say_level():
    speak("Level " + LEVEL_NAMES.get(level, str(level)))

def say_score():
    speak("You " + str(my_score) + ", opponent " + str(their_score))

# MESSAGES FROM THE HOST
# -------------------------------------#
def on_receive_game(address, state):
    global game_state, connected
    connected = True
    if state == 1:
        speak("Game started")
    else:
        speak(("Paused. " if game_state == 1 else "") + INTRO)
    game_state = state

def on_receive_ball(address, x, y):
    global ball_x, ball_y
    ball_x, ball_y = x, y

def on_receive_paddle(address, p1_y, p2_y):
    global my_paddle_y
    my_paddle_y = p1_y if MY_NUMBER == 1 else p2_y

def on_receive_hitpaddle(address, who):
    play("my_hit" if who == MY_NUMBER else "opponent_hit")

def on_receive_ballout(address, side):
    play("i_missed" if side == MY_NUMBER else "they_missed")    # side 1 is p1's side

def on_receive_ballbounce(address, wall):
    play("bounce_top" if wall == 1 else "bounce_bottom")

def on_receive_scores(address, p1_score, p2_score):
    global my_score, their_score
    my_score, their_score = (p1_score, p2_score) if MY_NUMBER == 1 else (p2_score, p1_score)
    say_score()

def on_receive_level(address, new_level):
    global level
    level = new_level    # silent, so an opponent's change stays secret until you say "level"

def on_receive_powerup(address, kind):
    global powerup, big_paddle
    powerup = kind
    if kind == 0:
        big_paddle = False
        speak("Power up over")
    elif kind == MY_NUMBER:
        speak("You are frozen")
    elif kind <= 2:
        speak("Opponent frozen")
    elif kind == MY_NUMBER + 2:
        speak("Big paddle ready. Say big paddle.")
    else:
        speak("Opponent can use a big paddle")

def on_receive_bigpaddle(address, *args):
    global big_paddle
    if address == "/p" + str(MY_NUMBER) + "bigpaddle":
        big_paddle = True
        speak("Big paddle on")
    else:
        speak("Opponent big paddle on")

def on_receive_hi(address, *args):
    speak("Opponent says hi")

dispatcher_player = dispatcher.Dispatcher()
dispatcher_player.map("/game", on_receive_game)
dispatcher_player.map("/ball", on_receive_ball)
dispatcher_player.map("/paddle", on_receive_paddle)
dispatcher_player.map("/hitpaddle", on_receive_hitpaddle)
dispatcher_player.map("/ballout", on_receive_ballout)
dispatcher_player.map("/ballbounce", on_receive_ballbounce)
dispatcher_player.map("/scores", on_receive_scores)
dispatcher_player.map("/level", on_receive_level)
dispatcher_player.map("/powerup", on_receive_powerup)
dispatcher_player.map("/p1bigpaddle", on_receive_bigpaddle)
dispatcher_player.map("/p2bigpaddle", on_receive_bigpaddle)
dispatcher_player.map("/hi", on_receive_hi)
# -------------------------------------#

# COMMANDS: the same words work spoken or typed
# -------------------------------------#
SEND = {"play": ("/setgame", 1), "start": ("/setgame", 1),
        "pause": ("/setgame", 0), "stop": ("/setgame", 0), "menu": ("/setgame", 0),
        "easy": ("/setlevel", 1), "hard": ("/setlevel", 2), "insane": ("/setlevel", 3),
        "big": ("/setbigpaddle", 0), "paddle": ("/setbigpaddle", 0),
        "hello": ("/hi", 0), "hi": ("/hi", 0), "hey": ("/hi", 0), "high": ("/hi", 0)}

def send(address, value):
    if address == "/setlevel" and game_state == 1:
        speak("Say pause first, then the level")    # the host only changes speed on the menu
    elif address == "/setbigpaddle" and powerup != MY_NUMBER + 2:
        speak("No big paddle yet")
    else:
        client.send_message(address, value)
        if address == "/hi":
            speak("Hi sent")
        if address == "/setlevel":
            speak("Level " + LEVEL_NAMES[value])

SOUNDS_LIKE = {"paws": "pause", "pose": "pause", "pours": "pause", "paused": "pause", "pauses": "pause",
               "levels": "level", "label": "level", "lever": "level", "labels": "level",
               "health": "help", "helps": "help", "kelp": "help",
               "scores": "score", "store": "score", "playing": "play", "plays": "play"}

def command(text):
    """Run the command in text. Returns False if there is none."""
    words = [SOUNDS_LIKE.get(word, word) for word in re.findall(r"[a-z]+", text.lower())]
    for word in words:
        if word in SEND:
            send(*SEND[word])
            return True
    if "level" in words:
        say_level()
    elif "score" in words:
        say_score()
    elif "help" in words:
        speak(HELP)
    elif "calibrate" in words or "calibration" in words:
        calibrate()
    else:
        return False
    return True

def calibrate():
    """Your hum while this runs becomes the middle note."""
    global MID_HZ, hums
    speak("Hum a comfortable note now")
    time.sleep(2.5)
    hums = []
    time.sleep(2)
    if len(hums) > 20:
        MID_HZ = float(np.median(hums))
        print("> middle note: " + str(round(MID_HZ)) + " Hz")
        speak("Got it")
        time.sleep(1)
    else:
        speak("No hum heard. Say calibrate to try again.")
        time.sleep(3.5)

def listen_to_speech():
    # its own thread, so the 1-2 s Google delay never slows the paddle
    r = sr.Recognizer()
    r.pause_threshold = 0.5    # a phrase ends after half a second of quiet
    with sr.Microphone() as source:
        r.adjust_for_ambient_noise(source)
        while True:
            audio = r.listen(source, phrase_time_limit=2)
            overlapped = time.time() - talked_at < 1.5    # the phrase overlapped the computer's voice
            try:
                result = r.recognize_google(audio, show_all=True)    # all of Google's guesses, best first
            except sr.UnknownValueError:
                continue
            except sr.RequestError:
                print("> voice commands need internet: type them instead")
                continue
            if not result:
                continue
            guesses = [guess["transcript"] for guess in result["alternative"]]
            if overlapped:    # drop guesses that are just the computer's own words echoing back
                said = set(re.findall(r"[a-z]+", last_said.lower()))
                guesses = [g for g in guesses if not said & set(re.findall(r"[a-z]+", g.lower()))]
            if not guesses:
                print("> ignored (computer's own voice)")
                continue
            print("> heard: " + " / ".join(guesses))
            if not any(command(guess) for guess in guesses):
                print("> not a command")
# -------------------------------------#

# MICROPHONE: hum to move the paddle
# -------------------------------------#
def volume_from_sound(frame):
    """Estimate volume of a frame of audio by Returning the RMS amplitude of the audio buffer (called frame in the argument)."""
    return np.sqrt(np.mean(frame**2))

def pitch_from_fft(frame, sample_rate):
    # This solution borrows heavily from code found online, then adapted by Prof. Lopes (to get rid of aubio library, which we used prior to 2025)
    """
    Estimate pitch from a frame of audio using FFT peak detection.
    frame: 1D numpy array of floats (mono audio)
    sample_rate: int
    """

    # Safety check
    if len(frame) == 0:
        return 0.0

    # Windowing to reduce spectral leakage
    window = np.hanning(len(frame))
    windowed = frame * window

    # FFT
    fft = np.fft.rfft(windowed)
    mag = np.abs(fft)

    # Ignore DC and find peak
    mag[0] = 0       # kill DC
    peak_index = np.argmax(mag)

    # If peak is at boundary, no interpolation possible
    if peak_index <= 0 or peak_index >= len(mag) - 1:
        return (peak_index * sample_rate) / len(frame)

    # --- Parabolic interpolation ---
    # Given three magnitude points: left, center, right
    alpha = mag[peak_index - 1]
    beta  = mag[peak_index]
    gamma = mag[peak_index + 1]

    # Parabolic peak offset relative to center index
    p = 0.5 * (alpha - gamma) / (alpha - 2*beta + gamma)

    # Interpolated bin
    true_index = peak_index + p

    # Frequency in Hz
    freq = true_index * sample_rate / len(frame)
    return freq

def sense_microphone():
    global hums, talked_at
    recent = []
    paddle_y = my_paddle_y
    step = PADDLE_SPEED * 1024 / 44100    # px per mic frame
    while True:
        samples = np.frombuffer(stream.read(1024, exception_on_overflow=False), dtype=np.float32)
        pitch = pitch_from_fft(samples, 44100)
        volume = volume_from_sound(samples)
        if debug:
            print("pitch: " + str(round(pitch)) + " Hz, volume: " + str(round(volume, 3)))
        if talking():
            talked_at = time.time()
        if volume < QUIET or not 60 < pitch < 1000 or from_speakers(pitch):
            recent = []
            paddle_y = my_paddle_y    # silence: the paddle stays where the host has it
            continue
        hums = (hums + [pitch])[-100:]
        recent = (recent + [pitch])[-7:]
        hum = np.median(recent)       # the median ignores sudden jumps
        if len(recent) < 3 or game_state != 1 or powerup == MY_NUMBER:
            continue
        if hum > MID_HZ * DEAD_ZONE:
            paddle_y = max(paddle_y - step, 25)     # up (y = 0 is the top)
        elif hum < MID_HZ / DEAD_ZONE:
            paddle_y = min(paddle_y + step, 425)    # down
        else:
            continue
        client.send_message("/setpaddle", int(paddle_y))
# -------------------------------------#

# SOUND OUT: three streams, so ball, paddle and events never cut each other off
# -------------------------------------#
def ball_sound_loop():
    last_x = ball_x
    while True:
        if game_state != 1:
            time.sleep(0.05)
            continue
        distance = min(abs(ball_x - MY_X) / 700, 1)    # 0 = at my paddle, 1 = at the far paddle
        volume = LOUDEST - (LOUDEST - QUIETEST) * distance
        cycle = np.zeros(int(SAMPLE_RATE * (FASTEST + (SLOWEST - FASTEST) * distance)), dtype=np.float32)
        pitch = y_to_pitch(ball_y)
        beep = make_note(pitch, pitch, 0.04, volume)
        coming = ball_x < last_x if MY_NUMBER == 1 else ball_x > last_x
        last_x = ball_x
        if not coming:
            beep = np.clip(beep * 4, -volume, volume) * 0.6    # going away: squash it into a buzz
        if lined_up():
            beep[:len(TSS)] += TSS
        cycle[:len(beep)] = beep
        ball_stream.write(cycle.tobytes())    # takes as long as the cycle, which sets the beep speed

def paddle_sound_loop():
    last_y = my_paddle_y
    while True:
        tick = np.zeros(int(SAMPLE_RATE * 0.05), dtype=np.float32)    # 20 ticks a second
        if game_state == 1 and abs(my_paddle_y - last_y) >= 1:
            pitch = y_to_pitch(my_paddle_y)
            tone = make_note(pitch, pitch, 0.03, 0.2) + make_note(3 * pitch, 3 * pitch, 0.03, 0.08)    # hollow
            if lined_up():
                tone += TSS
            tick[:len(tone)] = tone
        last_y = my_paddle_y
        paddle_stream.write(tick.tobytes())

def event_sound_loop():
    global speech, beeped_until, last_said
    while True:
        item = event_queue.get()
        if type(item) == str:
            print("> say: " + item)
            last_said = item
            if speech:
                speech.terminate()    # the newest news wins
            try:
                speech = subprocess.Popen(["say", "-r", str(SPEECH_RATE), item])
            except FileNotFoundError:    # no "say" outside macOS: the printed text has to do
                pass
        else:
            beeped_until = time.time() + len(item) / SAMPLE_RATE + 0.1
            event_stream.write(item.tobytes())

p = pyaudio.PyAudio()
stream = p.open(format=pyaudio.paFloat32, channels=1, rate=44100, input=True, frames_per_buffer=1024)
ball_stream = p.open(format=pyaudio.paFloat32, channels=1, rate=SAMPLE_RATE, output=True)
paddle_stream = p.open(format=pyaudio.paFloat32, channels=1, rate=SAMPLE_RATE, output=True)
event_stream = p.open(format=pyaudio.paFloat32, channels=1, rate=SAMPLE_RATE, output=True)
print("> mic: " + p.get_default_input_device_info()["name"] + ", sound out: " + p.get_default_output_device_info()["name"])
# -------------------------------------#

# START
# -------------------------------------#
client = udp_client.SimpleUDPClient(host_ip, host_port)
player_server = osc_server.BlockingOSCUDPServer((player_ip, player_port), dispatcher_player)    # in order, one at a time
for loop in (player_server.serve_forever, sense_microphone, ball_sound_loop, paddle_sound_loop, event_sound_loop):
    threading.Thread(target=loop, daemon=True).start()

calibrate()
threading.Thread(target=listen_to_speech, daemon=True).start()
print("> waiting for the host at " + host_ip + ":" + str(host_port) + "...")
while not connected:
    client.send_message("/connect", player_ip)
    time.sleep(1)
print("> connected as p" + str(MY_NUMBER) + ". Type a command to debug: " + HELP[4:])

while True:
    try:
        typed = input("> ")
    except EOFError:    # no keyboard, e.g. started in the background: voice only
        threading.Event().wait()
    parts = typed.split()
    if not parts or command(typed):
        continue
    if len(parts) == 2 and parts[1].isdigit():
        client.send_message("/" + parts[0], int(parts[1]))    # raw message, e.g. "setlevel 2"
    elif len(parts) == 1:
        client.send_message("/" + parts[0], 0)
    else:
        print("> unknown command")
