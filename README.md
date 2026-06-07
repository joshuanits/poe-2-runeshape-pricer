# poe-2-runeshape-pricer

Small OCR tool for Path of Exile 2 pricing. Press `F2` to capture the left side of the screen, OCR the rune text, match it against Poe2Scout pricing data, and show the result in a popup window.

## Requirements

- Python 3.12 or newer
- Windows
- Internet access for the Poe2Scout pricing API
- `uv`: https://docs.astral.sh/uv/getting-started/installation/

## Setup

1. Install dependencies:

	```bash
	uv sync
	```

## Run

Start the program with:

```bash
uv run python main.py
```

Then press `F2` in-game to capture and price the current screen region.

## Output

- Results appear in a popup window on the main monitor.
- The report shows the matched items table plus the highest-value line.
