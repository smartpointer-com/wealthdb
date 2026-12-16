package wizard

import (
	"bufio"
	"errors"
	"io"
)

// keyPress is one key press, as the menu reads it in raw mode.
type keyPress int

// The keys the menu tells apart.
const (
	keyOther keyPress = iota
	keyUp
	keyDown
	keyEnter
	keyDigit
	keyQuit      // q
	keyInterrupt // Ctrl+C, a byte in raw mode
	keyEOF       // Ctrl+D, or the end of the input
)

// readKey reads one key press from a terminal in raw mode. It returns
// the digit pressed for keyDigit. An escape sequence is read whole:
// ESC [ or ESC O, any parameters, and a final byte, of which A is up and
// B is down. An ESC followed by anything else is that next key.
func readKey(r *bufio.Reader) (keyPress, byte, error) {
	b, err := r.ReadByte()
	if errors.Is(err, io.EOF) {
		return keyEOF, 0, nil
	}
	if err != nil {
		return keyOther, 0, err
	}
	switch {
	case b == 0x1b:
		next, err := r.ReadByte()
		if err != nil {
			return keyOther, 0, nil
		}
		if next != '[' && next != 'O' {
			_ = r.UnreadByte()
			return readKey(r)
		}
		for {
			c, err := r.ReadByte()
			if err != nil {
				return keyOther, 0, nil
			}
			if c >= 0x40 && c <= 0x7e {
				switch c {
				case 'A':
					return keyUp, 0, nil
				case 'B':
					return keyDown, 0, nil
				}
				return keyOther, 0, nil
			}
		}
	case b == '\r' || b == '\n':
		return keyEnter, 0, nil
	case b >= '0' && b <= '9':
		return keyDigit, b - '0', nil
	case b == 'q' || b == 'Q':
		return keyQuit, 0, nil
	case b == 0x03:
		return keyInterrupt, 0, nil
	case b == 0x04:
		return keyEOF, 0, nil
	}
	return keyOther, 0, nil
}
