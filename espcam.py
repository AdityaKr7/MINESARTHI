import struct
import time
import cv2
import numpy as np
import serial

PORT = '/dev/ttyUSB0'
BAUD = 921600
HEADER = b'\xff\xaa\xbb\xcc'

# Open port without toggling DTR/RTS reset lines
ser = serial.Serial()
ser.port = PORT
ser.baudrate = BAUD
ser.timeout = 1
ser.dsrdtr = False
ser.rtscts = False
ser.open()
ser.dtr = False
ser.rts = False

buffer = bytearray()
frame_count = 0
last_log = time.time()

print(f"Connected to {PORT}. Waiting for frames (press RST on board if needed)...")

try:
    while True:
        chunk = ser.read(4096)
        if not chunk:
            if time.time() - last_log > 3:
                print("Still waiting... 0 bytes received (press RST on the ESP32-CAM-MB).")
                last_log = time.time()
            continue

        buffer.extend(chunk)

        while True:
            idx = buffer.find(HEADER)
            if idx == -1:
                if len(buffer) > 3:
                    # If text is arriving instead of headers, print a snippet
                    if b'rst:' in buffer or b'ets ' in buffer:
                        print("Boot log detected:", buffer[:120])
                    del buffer[:-3]
                break

            if idx > 0:
                del buffer[:idx]

            if len(buffer) < 8:
                break

            frame_len = struct.unpack('<I', buffer[4:8])[0]
            if frame_len == 0 or frame_len > 200000:
                del buffer[:4]
                continue

            if len(buffer) < 8 + frame_len:
                break

            jpg_bytes = bytes(buffer[8 : 8 + frame_len])
            del buffer[: 8 + frame_len]

            img_array = np.frombuffer(jpg_bytes, dtype=np.uint8)
            frame = cv2.imdecode(img_array, cv2.IMREAD_COLOR)

            if frame is not None:
                frame_count += 1
                if frame_count == 1:
                    print(f"First frame received! Resolution: {frame.shape[1]}x{frame.shape[0]}")
                cv2.imshow('ESP32-CAM USB Stream', frame)
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    raise KeyboardInterrupt

except KeyboardInterrupt:
    print("Stream stopped.")
finally:
    ser.close()
    cv2.destroyAllWindows()