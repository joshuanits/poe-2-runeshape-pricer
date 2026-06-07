import keyboard
import pyautogui
import easyocr
import pyperclip
import json
import logging
import queue
import re
import threading
import tkinter as tk
from difflib import SequenceMatcher
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from pathlib import Path
from tabulate import tabulate

API_URL = 'https://poe2scout.com/api/poe2/Leagues/runes/Items'
LOG_FILE = Path(__file__).with_name('poe-2-runeshape-pricer.log')
SCREENSHOT_DIR = Path(__file__).with_name('screenshots')
API_HEADERS = {
    'accept': 'application/json',
    'user-agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/126.0.0.0 Safari/537.36'
    ),
    'referer': 'https://poe2scout.com/',
    'origin': 'https://poe2scout.com',
}
FUZZY_THRESHOLD = 0.72

report_queue = queue.Queue()
ocr_lock = threading.Lock()
popup_window = None
popup_text = None
logger = logging.getLogger('poe_2_runeshape_pricer')
price_index = []
reader = None


def setup_logging():
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter(
        '%(asctime)s | %(levelname)s | %(name)s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )

    file_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)


def load_ocr_engine():
    global reader

    if reader is not None:
        return reader

    logger.info('Loading OCR engine')
    reader = easyocr.Reader(['en'])
    logger.info('OCR engine ready')
    return reader





def normalize_text(value):
    value = value or ''
    value = re.sub(r'\([^)]*\)', '', value)
    value = value.lower()
    value = re.sub(r'[^a-z0-9]+', ' ', value)
    return ' '.join(value.split())


def parse_quantity_and_name(line):
    line = line.strip()
    # OCR often reads 1x as Ix/lx. Treat that as quantity 1.
    match = re.match(r'^([0-9]+|[iIlL])\s*[xX]\s*(.+)$', line)
    if not match:
        return 1, line, line

    qty_token = match.group(1)
    item_name = match.group(2).strip()
    quantity = 1 if qty_token.lower() in {'i', 'l'} else int(qty_token)
    display_line = f'{quantity}x {item_name}'
    return quantity, item_name, display_line


def load_price_data():
    logger.info('Loading price data from Poe2Scout API')
    request = Request(API_URL, headers=API_HEADERS)
    try:
        with urlopen(request, timeout=20) as response:
            raw_items = json.loads(response.read().decode('utf-8'))
            logger.info('Loaded %d items from Poe2Scout API', len(raw_items))
    except HTTPError as exc:
        logger.exception('Poe2Scout API rejected the request')
        raise RuntimeError(f'Poe2Scout API rejected the request: {exc.code} {exc.reason}') from exc
    except URLError as exc:
        logger.exception('Poe2Scout API request failed')
        raise RuntimeError(f'Poe2Scout API request failed: {exc.reason}') from exc

    indexed = []
    for item in raw_items:
        text = item.get('Text') or ''
        name = item.get('Name') or ''
        item_type = item.get('Type') or ''
        price = float(item.get('CurrentPrice') or 0)

        candidates = {
            normalize_text(text),
            normalize_text(name),
            normalize_text(f'{name} {item_type}'),
        }
        candidates.discard('')

        indexed.append(
            {
                'item': item,
                'display_name': text or name,
                'price': price,
                'candidates': candidates,
            }
        )

    return indexed


def find_best_match(query, indexed_items):
    query_norm = normalize_text(query)
    if not query_norm:
        return None, 'none', 0.0

    exact_matches = [entry for entry in indexed_items if query_norm in entry['candidates']]
    if exact_matches:
        best_exact = max(
            exact_matches,
            key=lambda entry: max(
                SequenceMatcher(None, query_norm, cand).ratio() for cand in entry['candidates']
            ),
        )
        return best_exact, 'exact', 1.0

    best_entry = None
    best_score = 0.0

    for entry in indexed_items:
        score = max(SequenceMatcher(None, query_norm, cand).ratio() for cand in entry['candidates'])
        if score > best_score:
            best_score = score
            best_entry = entry

    if best_entry and best_score >= FUZZY_THRESHOLD:
        return best_entry, 'fuzzy', best_score

    return None, 'none', best_score


def format_price(value):
    if float(value).is_integer():
        return str(int(value))
    return f'{value:.2f}'


def should_ignore_line(line):
    normalized = normalize_text(line)
    return normalized.startswith('rueshape') or normalized.startswith('runeshape')


def build_report_from_screen():
    logger.info('Capturing screen for OCR')
    SCREENSHOT_DIR.mkdir(exist_ok=True)
    img = pyautogui.screenshot()

    width, height = img.size

    # Left third of the screen
    img = img.crop((0, 0, width // 3.2, height//5*4))

    filename = SCREENSHOT_DIR / f"capture_{datetime.now():%Y%m%d_%H%M%S}.png"
    img.save(filename)
    logger.debug('Saved screenshot to %s', filename)

    results = load_ocr_engine().readtext(str(filename))
    logger.debug('OCR returned %d text fragments', len(results))

    text = "\n".join(r[1] for r in results)

    ocr_lines = [line.strip() for line in text.splitlines() if line.strip()]
    logger.debug('Parsed %d OCR lines', len(ocr_lines))

    pricing_rows = []
    highest_row = None

    for line in ocr_lines:
        if should_ignore_line(line):
            continue

        qty, item_name, normalized_display = parse_quantity_and_name(line)
        match, match_type, score = find_best_match(item_name, price_index)

        if not match:
            pricing_rows.append([normalized_display, 'no match', '-', '-', '-'])
            continue

        each_price = match['price']
        total_price = each_price * qty

        if match_type == 'exact':
            confidence = 'exact'
        else:
            confidence = f'fuzzy {score:.2f}'

        row = [
            normalized_display,
            match['display_name'],
            format_price(each_price),
            format_price(total_price),
            confidence,
        ]
        pricing_rows.append(row)

        if highest_row is None or total_price > highest_row['total_price']:
            highest_row = {
                'source': normalized_display,
                'match': match['display_name'],
                'each_price': each_price,
                'total_price': total_price,
                'confidence': confidence,
            }

    pricing_table = tabulate(
        pricing_rows,
        headers=['OCR', 'Matched Item', 'Each', 'Total', 'Match'],
        tablefmt='github',
    )

    report = 'Pricing:\n' + pricing_table
    if highest_row:
        report += (
            '\n\nHighest price line: '
            f"{highest_row['source']} -> {highest_row['match']} "
            f"(each {format_price(highest_row['each_price'])}, "
            f"total {format_price(highest_row['total_price'])}, "
            f"{highest_row['confidence']})"
        )
    else:
        report += '\n\nHighest price line: none'

    logger.info('OCR report built with %d rows', len(pricing_rows))
    return report


def run_ocr_job():
    if not ocr_lock.acquire(blocking=False):
        logger.warning('OCR job skipped because another capture is already running')
        return

    try:
        logger.info('OCR job started')
        report = build_report_from_screen()
    except Exception as exc:
        logger.exception('OCR job failed')
        report = f'OCR failed: {exc}'
    finally:
        ocr_lock.release()
    report_queue.put(report)


def trigger_ocr():
    logger.debug('F2 hotkey pressed')
    threading.Thread(target=run_ocr_job, daemon=True).start()


def ensure_popup(root):
    global popup_window, popup_text

    if popup_window and popup_window.winfo_exists():
        return popup_window, popup_text

    popup_window = tk.Toplevel(root)
    popup_window.title('POE OCR Pricing')
    logger.debug('Created OCR popup window')

    screen_width = root.winfo_screenwidth()
    screen_height = root.winfo_screenheight()
    window_width = 800
    window_height = 400
    pos_x = (screen_width - window_width) // 2
    pos_y = (screen_height - window_height) // 2
    popup_window.geometry(f'{window_width}x{window_height}+{pos_x}+{pos_y}')

    popup_text = tk.Text(popup_window, wrap=tk.WORD, font=('Consolas', 10))
    popup_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

    return popup_window, popup_text


def show_report(root, report):
    window, text_widget = ensure_popup(root)
    text_widget.configure(state=tk.NORMAL)
    text_widget.delete('1.0', tk.END)
    text_widget.insert(tk.END, report)
    text_widget.configure(state=tk.DISABLED)

    window.deiconify()
    window.lift()
    window.attributes('-topmost', True)
    window.after(250, lambda: window.attributes('-topmost', False))
    window.focus_force()
    logger.info('Displayed OCR report in popup window')


def process_reports(root):
    latest_report = None
    while not report_queue.empty():
        latest_report = report_queue.get_nowait()

    if latest_report is not None:
        show_report(root, latest_report)

    root.after(200, lambda: process_reports(root))


def on_app_close(root):
    logger.info('Application closing')
    keyboard.unhook_all_hotkeys()
    root.destroy()

def main():
    global price_index

    setup_logging()
    logger.info('Starting poe-2-runeshape-pricer application')
    logger.info('Initializing price index and OCR engine')
    price_index = load_price_data()
    logger.info('Price index ready with %d candidate items', len(price_index))
    load_ocr_engine()
    root = tk.Tk()
    root.withdraw()

    keyboard.add_hotkey('F2', trigger_ocr)
    logger.info('Registered F2 hotkey')
    process_reports(root)

    root.protocol('WM_DELETE_WINDOW', lambda: on_app_close(root))
    root.mainloop()


if __name__ == '__main__':
    main()