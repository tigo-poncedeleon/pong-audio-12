"""
    # PONG PLAYER EXAMPLE

    HOW TO CONNECT TO HOST AS PLAYER 1
    > python pong-audio-player.py p1 --host_ip HOST_IP --host_port 5005 --player_ip YOUR_IP --player_port 5007

    HOW TO CONNECT TO HOST AS PLAYER 2
    > python pong-audio-player.py p2 --host_ip HOST_IP --host_port 5006 --player_ip YOUR_IP --player_port 5008

    about IP and ports: 127.0.0.1 means your own computer, change it to play across computer under the same network. port numbers are picked to avoid conflits.

    DEBUGGING:
    
    You can use keyboards to send command, such as "g 1" to start the game, see the end of this file

"""
import pyaudio
from playsound import playsound
import argparse
import time

from pythonosc import osc_server
from pythonosc import dispatcher
from pythonosc import udp_client

import threading
# speech recognition (default using google, requiring internet, and is very slow; hint: either do not use speech or switch to a local and faster recognizer, such as sphinx)
import speech_recognition as sr
import wave
import numpy as np
import subprocess  # built in: runs the Mac "say" command
import queue       # built in: plays event sounds in order

mode = ''
debug = False
quit = False

host_ip = "127.0.0.1"
host_port_1 = 5005 # you are player 1 if you talk to this port
host_port_2 = 5006
player_1_ip = "127.0.0.1"
player_2_ip = "127.0.0.1"
player_1_port = 5007
player_2_port = 5008

player_ip = "127.0.0.1"
player_port = 0
host_port = 0

if __name__ == '__main__' :

    parser = argparse.ArgumentParser(description='Program description')
    parser.add_argument('mode', help='host, player (ip & port required)')
    parser.add_argument('--host_ip', type=str, required=False)
    parser.add_argument('--host_port', type=int, required=False)
    parser.add_argument('--player_ip', type=str, required=False)
    parser.add_argument('--player_port', type=int, required=False)
    parser.add_argument('--debug', action='store_true', help='show debug info')
    args = parser.parse_args()
    print("> run as " + args.mode)
    mode = args.mode
    if (args.host_ip):
        host_ip = args.host_ip
    if (args.host_port):
        host_port = args.host_port
    if (args.player_ip):
        player_ip = args.player_ip
    if (args.player_port):
        player_port = args.player_port
    if (args.debug):
        debug = True

# BOT: "python pong-audio-player-no-aubio.py bot" plays as p2, an opponent for p1.
# It only moves its own paddle toward the ball, at a limited speed, so it can miss.
BOT_SPEED = 2.5  # px per frame: lower = easier bot, higher = harder
if mode == 'bot':
    bot_client = udp_client.SimpleUDPClient(host_ip, host_port_2)
    bot_y = 225

    def bot_on_ball(address, x, y):
        global bot_y
        bot_y += min(max(y - bot_y, -BOT_SPEED), BOT_SPEED)
        bot_client.send_message("/setpaddle", int(max(bot_y, 1)))    # the host ignores 0

    bot_dispatcher = dispatcher.Dispatcher()
    bot_dispatcher.map("/ball", bot_on_ball)
    bot_server = osc_server.BlockingOSCUDPServer((player_ip, player_2_port), bot_dispatcher)
    bot_client.send_message("/connect", player_ip)
    print("> bot is playing as p2")
    bot_server.serve_forever()

# SOUNDS: change any sound here
# -------------------------------------#
# Which player am I?
MY_NUMBER, MY_X = 1, 50       # p1: left paddle
if mode == 'p2':
    MY_NUMBER, MY_X = 2, 750  # p2: right paddle

# HOW TO LISTEN
#   PITCH  = ball height.  High beep = ball near the top. Low beep = ball near the bottom.
#   SPEED  = ball distance. Fast beeps = ball close to me. Slow beeps = ball far away.
#   VOLUME = ball distance. Loud = close to me. Quiet = far away.
#   SOUND TYPE = ball direction. Clean "beep" = coming toward me. Buzzy "bzz" = going away to the opponent.
#   "tss"  = ball is level with my paddle right now. Stay there.
#   hollow beep = my paddle moved. Its pitch = my paddle's height, on the same scale as the ball.

SAMPLE_RATE = 44100
LOW_PITCH = 150       # Hz, ball at the bottom
HIGH_PITCH = 2400     # Hz, ball at the top (4 octaves higher)
FASTEST = 0.1         # seconds between ball beeps when the ball is at my paddle (10 a second)
SLOWEST = 0.5         # seconds between ball beeps when the ball is at the opponent's paddle (2 a second)
BEEP_LENGTH = 0.04    # seconds per ball beep
LOUDEST = 0.6         # ball volume at my paddle
QUIETEST = 0.03       # ball volume at the opponent's paddle (20 times quieter)
LINED_UP = 25         # px: the host's hit zone around the paddle center
EVENT_VOLUME = 0.4
LEVEL_NAMES = {1: "easy", 2: "hard", 3: "insane"}

# 0.03 s "tss" noise, added to the ball beep when the ball is level with my paddle
TSS = np.random.uniform(-1, 1, 1323) * np.linspace(1, 0, 1323) * 0.35

# Event sounds. Each is a list of (start Hz, end Hz, seconds). 0 Hz = silence. Or a .wav file.
SOUNDS = {
    "bounce_top":               [(2000, 1000, 0.06)],                  # high chirp down: top wall
    "bounce_bottom":            [(150, 450, 0.06)],                    # low chirp up: bottom wall
    "my_hit":                   "hit.wav",                             # I hit the ball
    "opponent_hit":             [(700, 350, 0.08)],                    # falling thunk: opponent hit the ball
    "i_missed":                 [(300, 80, 0.4)],                      # long low slide down: ball went out on my side
    "they_missed":              [(600, 1500, 0.3)],                    # high slide up: ball went out on their side
    "point_me":                 [(523, 523, 0.1), (784, 784, 0.2)],    # two notes up: I scored
    "point_opponent":           [(392, 392, 0.1), (262, 262, 0.2)],    # two notes down: opponent scored
    "freeze_me":                [(600, 600, 0.08), (450, 450, 0.08), (300, 300, 0.16)],    # three notes down: I'm frozen
    "freeze_opponent":          [(300, 300, 0.08), (450, 450, 0.08), (600, 600, 0.16)],    # three notes up: opponent frozen
    "bigpaddle_ready_me":       [(1000, 1000, 0.07), (0, 0, 0.05), (1000, 1000, 0.07)],    # high double beep: I can use big paddle
    "bigpaddle_ready_opponent": [(250, 250, 0.07), (0, 0, 0.05), (250, 250, 0.07)],        # low double beep: opponent can
    "powerup_over":             [(500, 500, 0.05)],                    # soft blip: powerup ended
    "bigpaddle_on_me":          [(300, 1200, 0.3)],                    # rising whoosh: my big paddle is on
    "bigpaddle_on_opponent":    [(200, 600, 0.3)],                     # lower whoosh: opponent's big paddle is on
}

def y_to_pitch(y):
    """Higher ball = higher pitch."""
    y = min(max(y, 0), 450)
    return LOW_PITCH * (HIGH_PITCH / LOW_PITCH) ** ((450 - y) / 450)

def distance_from_me(x):
    """0 = ball at my paddle, 1 = ball at the opponent's paddle."""
    return min(abs(x - MY_X) / 700, 1)

def paddle_beep(y):
    """My paddle: same pitch scale as the ball, but hollow-sounding so it's easy to tell apart."""
    pitch = y_to_pitch(y)
    return make_note(pitch, pitch, 0.04, 0.3) + make_note(3 * pitch, 3 * pitch, 0.04, 0.12)

# Game state, kept up to date by the handlers below
game_state = 0              # 0 = menu/paused, 1 = playing
current_level = 1           # the host starts on level 1
ball_x, ball_y = 400, 225
my_paddle_y = 225
last_beep_paddle_y = -1     # -1 so the first paddle beep always plays
my_score, opponent_score = 0, 0
# -------------------------------------#

# GAME INFO

# functions receiving messages from host

# /ball and /paddle come 60 times a second, so only print every 30th
ball_print_count = 0
paddle_print_count = 0

def on_receive_game(address, *args):
    global game_state
    print("> [/game] game state: " + str(args[0]) + "   (0 = menu/paused, 1 = playing)")
    if args[0] == 1:
        speak("Game started")
    else:
        speak(("Paused" if game_state == 1 else "Ready") + ". Say play, easy, hard, or insane.")
    game_state = args[0]

def on_receive_ball(address, *args):
    global ball_print_count, ball_x, ball_y
    ball_x, ball_y = args[0], args[1]
    ball_print_count = ball_print_count + 1
    if ball_print_count % 30 == 0:
        print("> [/ball] ball x, y: " + str(round(args[0])) + ", " + str(round(args[1])) + "   (x 0-800 left to right, y 0-450 top to bottom)")

def on_receive_paddle(address, *args):
    global paddle_print_count, my_paddle_y
    my_paddle_y = args[MY_NUMBER - 1]    # p1's paddle comes first, p2's second
    paddle_print_count = paddle_print_count + 1
    if paddle_print_count % 30 == 0:
        print("> [/paddle] paddle y: p1 = " + str(round(args[0])) + ", p2 = " + str(round(args[1])) + "   (0 = top, 450 = bottom)")

def on_receive_hitpaddle(address, *args):
    print("> [/hitpaddle] ball hit paddle " + str(args[0]) + "   (1 = left/p1, 2 = right/p2)")
    play("my_hit" if args[0] == MY_NUMBER else "opponent_hit")

def on_receive_ballout(address, *args):
    print("> [/ballout] ball went out side " + str(args[0]) + "   (1 = left, p2 scores; 2 = right, p1 scores)")
    play("i_missed" if args[0] == MY_NUMBER else "they_missed")    # side 1 = p1's side, side 2 = p2's

def on_receive_ballbounce(address, *args):
    print("> [/ballbounce] ball bounced off wall " + str(args[0]) + "   (1 = top, 2 = bottom)")
    play("bounce_top" if args[0] == 1 else "bounce_bottom")

def on_receive_scores(address, *args):
    global my_score, opponent_score
    print("> [/scores] p1 " + str(args[0]) + " vs. p2 " + str(args[1]))
    time.sleep(0.05)    # let the "ball out" sound, sent just before this, play first
    mine, theirs = args[MY_NUMBER - 1], args[2 - MY_NUMBER]
    if mine > my_score:
        play("point_me")
    elif theirs > opponent_score:
        play("point_opponent")
    my_score, opponent_score = mine, theirs
    announce_score()

def on_receive_level(address, *args):
    global current_level
    print("> [/level] level now: " + str(args[0]) + "   (1 = easy, 2 = hard, 3 = insane)")
    current_level = args[0]
    announce_level()

def announce_level():
    speak("Level " + LEVEL_NAMES[current_level])

def announce_score():
    speak("You " + str(my_score) + ", them " + str(opponent_score))

# voice and typed commands: word -> message to the host
COMMANDS = {"play": ("/setgame", 1), "start": ("/setgame", 1), "pause": ("/setgame", 0), "menu": ("/setgame", 0),
            "easy": ("/setlevel", 1), "hard": ("/setlevel", 2), "insane": ("/setlevel", 3),
            "big": ("/setbigpaddle", 0), "hi": ("/hi", 0), "hello": ("/hi", 0), "hey": ("/hi", 0)}

def command(text):
    """Run a voice or typed command. Returns False if no command word was found."""
    words = text.lower().split()
    if "level" in words:
        announce_level()
        return True
    if "score" in words:
        announce_score()
        return True
    for word in words:
        if word in COMMANDS:
            client.send_message(*COMMANDS[word])
            if COMMANDS[word][0] == "/hi":
                speak("Hi sent")
            return True
    return False

def on_receive_powerup(address, *args):
    print("> [/powerup] powerup now: " + str(args[0]) + "   (0 = none, 1 = p1 frozen, 2 = p2 frozen, 3 = p1 can use big paddle, 4 = p2 can use big paddle)")
    kind = args[0]
    if kind == 0:
        play("powerup_over")
    elif kind == MY_NUMBER:        # 1 freezes p1, 2 freezes p2
        play("freeze_me")
    elif kind <= 2:
        play("freeze_opponent")
    elif kind == MY_NUMBER + 2:    # 3 = big paddle for p1, 4 = for p2
        play("bigpaddle_ready_me")
    else:
        play("bigpaddle_ready_opponent")

def on_receive_p1_bigpaddle(address, *args):
    print("> [/p1bigpaddle] p1 has a big paddle now")
    play("bigpaddle_on_me" if MY_NUMBER == 1 else "bigpaddle_on_opponent")

def on_receive_p2_bigpaddle(address, *args):
    print("> [/p2bigpaddle] p2 has a big paddle now")
    play("bigpaddle_on_me" if MY_NUMBER == 2 else "bigpaddle_on_opponent")

def on_receive_hi(address, *args):
    print("> [/hi] opponent says hi!")
    speak("Hi received")

dispatcher_player = dispatcher.Dispatcher()
dispatcher_player.map("/hi", on_receive_hi)
dispatcher_player.map("/game", on_receive_game)
dispatcher_player.map("/ball", on_receive_ball)
dispatcher_player.map("/paddle", on_receive_paddle)
dispatcher_player.map("/ballout", on_receive_ballout)
dispatcher_player.map("/ballbounce", on_receive_ballbounce)
dispatcher_player.map("/hitpaddle", on_receive_hitpaddle)
dispatcher_player.map("/scores", on_receive_scores)
dispatcher_player.map("/level", on_receive_level)
dispatcher_player.map("/powerup", on_receive_powerup)
dispatcher_player.map("/p1bigpaddle", on_receive_p1_bigpaddle)
dispatcher_player.map("/p2bigpaddle", on_receive_p2_bigpaddle)
# -------------------------------------#

# CONTROL

# TODO add your audio control so you can play the game eyes free and hands free! add function like "client.send_message()" to control the host game
# We provided two examples to use audio input, but you don't have to use these. You are welcome to use any other library/program, as long as it respects the OSC protocol from our host (which you cannot change)

# example 1: speech recognition functions using google api
# -------------------------------------#
def listen_to_speech():
    # runs in its own thread, so the 1-2 s Google delay never slows the paddle
    r = sr.Recognizer()
    with sr.Microphone() as source:
        r.adjust_for_ambient_noise(source)
        while not quit:
            audio = r.listen(source, phrase_time_limit=2)
            try:
                text = r.recognize_google(audio)
            except sr.UnknownValueError:
                continue
            except sr.RequestError:
                print("> [speech] no internet")
                continue
            print("> [heard] " + text)
            command(text)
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


# example 2: pitch & volume detection
# -------------------------------------#
# PyAudio object.
p = pyaudio.PyAudio()
# Open stream.
stream = p.open(format=pyaudio.paFloat32,
    channels=1, rate=44100, input=True,
    frames_per_buffer=1024)

LOW_HZ, HIGH_HZ = 120, 350    # my hum range: lowest note = paddle bottom, highest = top
QUIET = 0.01                  # quieter than this = silence, paddle holds still
GLIDE = 0.2                   # paddle moves 20% of the way to my hum each reading: smaller = smoother but slower
voice_pitch = 0               # smoothed hum pitch, used to calibrate

def sense_microphone():
    global quit
    global debug
    global voice_pitch
    recent = []
    paddle_y = sent_y = 225
    while not quit:
        data = stream.read(1024,exception_on_overflow=False)
        samples = np.frombuffer(data,dtype=np.float32)
        pitch = pitch_from_fft(samples, 44100)
        volume = volume_from_sound(samples)
        if debug: 
            print("pitch: "+str(pitch) + " Hz")
            print("volume: "+str(volume) + " (not dB)")
        if volume < QUIET or not 60 < pitch < 1000:
            continue
        recent = (recent + [pitch])[-7:]
        voice_pitch = np.median(recent)    # median ignores sudden jumps
        high = min(max(np.log(voice_pitch / LOW_HZ) / np.log(HIGH_HZ / LOW_HZ), 0), 1)
        target = 450 - 449 * high          # high hum = top; never 0, the host ignores 0
        paddle_y += (target - paddle_y) * GLIDE
        if game_state == 1 and abs(int(paddle_y) - sent_y) >= 2:
            sent_y = int(paddle_y)
            client.send_message("/setpaddle", sent_y)
# -------------------------------------#

# speech recognition thread (hint: google API is very slow, if you want to use speech, you might consider switching to Sphinx!)
# -------------------------------------#
speech_thread = threading.Thread(target=listen_to_speech, args=())
speech_thread.daemon = True
speech_thread.start()

# pitch & volume detection
# -------------------------------------#
# start a thread to detect pitch and volume
microphone_thread = threading.Thread(target=sense_microphone, args=())
microphone_thread.daemon = True
microphone_thread.start()
# -------------------------------------#

# Play some fun sounds?
# -------------------------------------#
def hit():
    playsound('hit.wav', False)

hit()
# -------------------------------------#

# AUDIO OUTPUT: plays the sounds set up at the top
# -------------------------------------#
def make_note(start_hz, end_hz, seconds, volume):
    """A beep that slides from start_hz to end_hz. 0 Hz = silence."""
    n = int(SAMPLE_RATE * seconds)
    note = np.sin(2 * np.pi * np.cumsum(np.linspace(start_hz, end_hz, n)) / SAMPLE_RATE) * volume
    fade = min(220, n // 2)    # 5 ms fade in and out, so no clicks
    note[:fade] *= np.linspace(0, 1, fade)
    note[n - fade:] *= np.linspace(1, 0, fade)
    return note

event_queue = queue.Queue()    # event sounds and speech wait here and play in order
speech = None

def play(name):
    notes = SOUNDS[name]
    if type(notes) == str:
        playsound(notes, False)    # .wav file
        return
    sound = np.concatenate([make_note(start, end, secs, EVENT_VOLUME) for start, end, secs in notes])
    event_queue.put(sound.astype(np.float32))

def speak(text):
    event_queue.put(text)

def event_sound_loop():
    global speech
    while True:
        item = event_queue.get()
        if type(item) == str:
            print("> [speak] " + item)
            if speech is not None:
                speech.terminate()    # stop old speech so it never piles up
            speech = subprocess.Popen(["say", "-r", "220", item])
        else:
            event_stream.write(item.tobytes())

def ball_and_paddle_sound_loop():
    global last_beep_paddle_y
    last_ball_x = ball_x
    while True:
        if game_state != 1:
            time.sleep(0.05)    # silent when not playing
            continue
        # closer to me = louder and faster beeps
        distance = distance_from_me(ball_x)
        volume = LOUDEST - (LOUDEST - QUIETEST) * distance
        cycle = np.zeros(int(SAMPLE_RATE * (FASTEST + (SLOWEST - FASTEST) * distance)), dtype=np.float32)

        # ball beep: pitch = height
        pitch = y_to_pitch(ball_y)
        beep = make_note(pitch, pitch, BEEP_LENGTH, volume)
        moved = ball_x - last_ball_x
        last_ball_x = ball_x
        coming = moved < 0 if MY_NUMBER == 1 else moved > 0    # p1 is on the left, p2 on the right
        if not coming:
            beep = np.clip(beep * 4, -volume, volume) * 0.6    # going away: squash the beep into a buzzy "bzz"
        if abs(ball_y - my_paddle_y) < LINED_UP:
            beep[:len(TSS)] += TSS    # compares where things are now, never predicts
        cycle[:len(beep)] = beep

        # paddle beep, in the gap after the ball beep, only when my paddle moved
        if abs(my_paddle_y - last_beep_paddle_y) >= 2:
            tone = paddle_beep(my_paddle_y)
            start = int(SAMPLE_RATE * 0.05)
            cycle[start:start + len(tone)] = tone
            last_beep_paddle_y = my_paddle_y

        ball_stream.write(cycle.tobytes())    # playing the cycle takes as long as the gap, which sets the beep speed

# separate outputs for ball beeps and events, so they never cut each other off
ball_stream = p.open(format=pyaudio.paFloat32, channels=1, rate=SAMPLE_RATE, output=True)
event_stream = p.open(format=pyaudio.paFloat32, channels=1, rate=SAMPLE_RATE, output=True)
threading.Thread(target=ball_and_paddle_sound_loop, daemon=True).start()
threading.Thread(target=event_sound_loop, daemon=True).start()
# -------------------------------------#

# OSC connection
# -------------------------------------#
# used to send messages to host
if mode == 'p1':
    host_port = host_port_1
if mode == 'p2':
    host_port = host_port_2

if (mode == 'p1') or (mode == 'p2'):
    client = udp_client.SimpleUDPClient(host_ip, host_port)
    print("> connected to server at "+host_ip+":"+str(host_port))

# OSC thread
# -------------------------------------#
# Player OSC port
if mode == 'p1':
    player_port = player_1_port
if mode == 'p2':
    player_port = player_2_port

player_server = osc_server.ThreadingOSCUDPServer((player_ip, player_port), dispatcher_player)
player_server_thread = threading.Thread(target=player_server.serve_forever)
player_server_thread.daemon = True
player_server_thread.start()
# -------------------------------------#
client.send_message("/connect", player_ip)

# MAIN LOOP
# manual input for debugging
# -------------------------------------#
print("> hum (mmm) low = paddle down, high = paddle up. To calibrate: hum your lowest note and type low, your highest and type high")
print("> say or type: hi, play, pause, easy, hard, insane, big paddle, level, score")
while True:
    m = input("> send: ")
    cmd = m.split(' ')
    if m == "low" or m == "high":    # calibrate while humming
        if m == "low":
            LOW_HZ = voice_pitch
        else:
            HIGH_HZ = voice_pitch
        print("> hum range: " + str(round(LOW_HZ)) + " to " + str(round(HIGH_HZ)) + " Hz")
        continue
    if command(m):    # same commands as voice: play, pause, easy, hi, level, score...
        continue
    if len(cmd) == 2:
        client.send_message("/"+cmd[0], int(cmd[1]))
    if len(cmd) == 1:
        client.send_message("/"+cmd[0], 0)
    
    # this is how client send messages to server
    # send paddle position 200 (it should be between 0 - 450):
    # client.send_message('/p', 200)
    # set level to 3:
    # client.send_message('/l', 3)
    # start the game:
    # client.send_message('/g', 1)
    # pause the game:
    # client.send_message('/g', 0)
    # big paddle if received power up:
    # client.send_message('/b', 0)
