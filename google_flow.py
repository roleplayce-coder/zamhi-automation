import subprocess
import time
import random
import os
from pathlib import Path
import requests
import pyperclip
import undetected_chromedriver as uc
from dotenv import load_dotenv
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.action_chains import ActionChains
from selenium.common.exceptions import TimeoutException, ElementClickInterceptedException

from img_prompt import IMAGE_PROMPTS

# ----------------------------------------------------------------------
# 0. Load credentials
# ----------------------------------------------------------------------
ENV_PATH = Path(__file__).parent / ".env"
load_dotenv(dotenv_path=ENV_PATH)

GOOGLE_EMAIL = os.getenv("EMAIL")
GOOGLE_PASSWORD = os.getenv("PASSWORD")
if not GOOGLE_EMAIL or not GOOGLE_PASSWORD:
    print("[DIAG] ❌ EMAIL or PASSWORD missing from .env.")
    raise SystemExit(1)

# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------
IMAGES_PER_PROMPT = 1
OUTPUT_ASPECT_ICON = "crop_square"

DOWNLOAD_DIR = Path(__file__).parent / "downloads"
DOWNLOAD_DIR.mkdir(exist_ok=True)

GENERATION_TIMEOUT = 240
STABLE_POLLS = 3
POLL_INTERVAL = 2

CLICK_DELAY_MIN = 2.0
CLICK_DELAY_MAX = 3.0
TYPE_DELAY_MIN = 0.06
TYPE_DELAY_MAX = 0.18
PASTE_WAIT = 2.0              # seconds to wait after pasting, before Start generation

def mask(email):
    if "@" not in email: return "***"
    u, d = email.split("@", 1)
    return f"{u[0]}***{u[-1]}@{d}" if len(u) > 2 else f"**@{d}"

print(f"[DIAG] Credentials loaded for: {mask(GOOGLE_EMAIL)}")
print(f"[DIAG] Loaded {len(IMAGE_PROMPTS)} prompts from img_prompt.py")

# ----------------------------------------------------------------------
# Human-behaviour helpers
# ----------------------------------------------------------------------
def human_pause(min_s=0.4, max_s=1.2, label=""):
    d = random.uniform(min_s, max_s)
    if label:
        print(f"[DIAG]   ⏸ {label} ({d:.1f}s)")
    time.sleep(d)

def human_click(driver, element, label="button"):
    delay = random.uniform(CLICK_DELAY_MIN, CLICK_DELAY_MAX)
    print(f"[DIAG]   ⏳ {delay:.1f}s before clicking '{label}'...")
    time.sleep(delay)
    try:
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", element)
    except Exception:
        pass
    time.sleep(random.uniform(0.2, 0.5))
    try:
        ActionChains(driver).move_to_element(element).pause(0.2).click(element).perform()
    except ElementClickInterceptedException:
        print(f"[DIAG]   ⚠️ Click intercepted on '{label}', using JS click.")
        driver.execute_script("arguments[0].click();", element)
    time.sleep(random.uniform(0.4, 0.9))
    print(f"[DIAG]   ✅ Clicked '{label}'.")

def human_type(element, text):
    """Still used for email/password on Google's sign-in page."""
    for ch in text:
        element.send_keys(ch)
        time.sleep(random.uniform(TYPE_DELAY_MIN, TYPE_DELAY_MAX))
        if random.random() < 0.03:
            time.sleep(random.uniform(0.3, 0.7))

# ----------------------------------------------------------------------
# Paste helper (used for prompts)
# ----------------------------------------------------------------------
def paste_prompt(driver, prompt_text, prompt_box, wait_after=PASTE_WAIT):
    ActionChains(driver).move_to_element(prompt_box).pause(0.3).click(prompt_box).perform()
    human_pause(0.4, 0.8, "focus editor")

    try:
        prompt_box.send_keys(Keys.CONTROL + "a")
        prompt_box.send_keys(Keys.DELETE)
        human_pause(0.2, 0.4, "clear editor")
    except Exception:
        pass

    pasted = False
    try:
        pyperclip.copy(prompt_text)
        ActionChains(driver).key_down(Keys.CONTROL).send_keys("v").key_up(Keys.CONTROL).perform()
        print("[DIAG]   📋 Pasted prompt via Ctrl+V.")
        pasted = True
    except Exception as e:
        print(f"[DIAG]   ⚠️ Ctrl+V failed: {e}. Trying JS fallback...")

    if not pasted:
        try:
            driver.execute_script("""
                const el = arguments[0];
                const text = arguments[1];
                el.focus();
                el.innerHTML = '<p>' + text.replace(/\\n/g, '</p><p>') + '</p>';
                el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: true }));
                el.dispatchEvent(new Event('paste', { bubbles: true, cancelable: true }));
            """, prompt_box, prompt_text)
            print("[DIAG]   📋 Pasted prompt via JS fallback.")
            pasted = True
        except Exception as e2:
            print(f"[DIAG]   ❌ JS fallback also failed: {e2}")
            return False

    print(f"[DIAG]   ⏸ Waiting {wait_after}s after paste...")
    time.sleep(wait_after)

    typed = (prompt_box.text or prompt_box.get_attribute("innerText") or "").strip()
    if not typed:
        print("[DIAG]   ⚠️ Editor appears empty after paste.")
    return bool(typed)

# ----------------------------------------------------------------------
# Flow-specific helpers
# ----------------------------------------------------------------------
def ensure_settings(driver, aspect_ratio_icon=OUTPUT_ASPECT_ICON, output_count=IMAGES_PER_PROMPT):
    try:
        trigger = WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "span.settings-summary"))
        )
    except TimeoutException:
        print("[DIAG]   ⚠️ settings-summary not found.")
        return False

    try:
        summary_full = (trigger.get_attribute("textContent") or "").replace(" ", "")
        already = (aspect_ratio_icon in summary_full) and (f"x{output_count}" in summary_full)
    except Exception:
        already = False

    if already:
        print(f"[DIAG]   ✅ Settings already correct ({aspect_ratio_icon}, x{output_count}).")
        return True

    print(f"[DIAG]   ⚙️ Reconfiguring settings → {aspect_ratio_icon}, x{output_count}")
    human_click(driver, trigger, "settings trigger")
    human_pause(1.0, 1.8, "settings panel opening")

    try:
        ratio_opt = WebDriverWait(driver, 15).until(
            EC.element_to_be_clickable(
                (By.XPATH,
                 f"//*[self::button or self::div or self::span]"
                 f"[.//mat-icon[normalize-space()='{aspect_ratio_icon}']]")
            )
        )
        human_click(driver, ratio_opt, f"aspect ratio {aspect_ratio_icon}")
        human_pause(0.8, 1.5)
    except TimeoutException:
        print(f"[DIAG]   ❌ Could not find aspect ratio option '{aspect_ratio_icon}'.")
        driver.save_screenshot("ratio_option_not_found.png")
        return False

    try:
        count_opt = WebDriverWait(driver, 15).until(
            EC.element_to_be_clickable(
                (By.XPATH,
                 f"//*[self::button or self::div or self::span]"
                 f"[normalize-space(.)='x{output_count}']")
            )
        )
        human_click(driver, count_opt, f"output count x{output_count}")
        human_pause(0.8, 1.5)
    except TimeoutException:
        print(f"[DIAG]   ❌ Could not find output count 'x{output_count}'.")
        driver.save_screenshot("count_option_not_found.png")
        return False

    try:
        ActionChains(driver).send_keys(Keys.ESCAPE).perform()
        human_pause(0.5, 1.0)
    except Exception:
        pass
    return True

def get_current_media_ids(driver):
    return {img.get_attribute("data-media-id")
            for img in driver.find_elements(By.CSS_SELECTOR, "img.image")
            if img.get_attribute("data-media-id")}

def wait_for_new_images(driver, existing_ids, expected_count, timeout=None):
    timeout = timeout or GENERATION_TIMEOUT
    start = time.time()
    stable_count = 0
    prev_new_count = 0

    while time.time() - start < timeout:
        current = get_current_media_ids(driver)
        new_ids = current - existing_ids
        new_count = len(new_ids)

        if new_count > 0 and new_count == prev_new_count:
            stable_count += 1
            print(f"[DIAG]     {new_count}/{expected_count} new image(s) — stable {stable_count}/{STABLE_POLLS}")
        else:
            if new_count != prev_new_count:
                print(f"[DIAG]     New image count: {new_count}/{expected_count}")
            stable_count = 0
        prev_new_count = new_count

        if new_count >= expected_count and stable_count >= STABLE_POLLS:
            return new_ids

        if new_count == 0 and (time.time() - start) > 10:
            try:
                driver.execute_script("""
                    document.querySelectorAll('.cdk-virtual-scroll-content-wrapper')
                        .forEach(c => { if (c.parentElement)
                            c.parentElement.scrollTop = c.parentElement.scrollHeight; });
                """)
            except Exception:
                pass

        time.sleep(POLL_INTERVAL)

    print(f"[DIAG]     ⚠️ Timeout: got {prev_new_count}/{expected_count} new images.")
    return get_current_media_ids(driver) - existing_ids

def download_image(session, img_url, save_path_base):
    urls = []
    if "=s512-rw" in img_url:
        urls.append(img_url.replace("=s512-rw", "=s2048-rw"))
        urls.append(img_url.replace("=s512-rw", "=s1024-rw"))
    urls.append(img_url)
    for url in urls:
        try:
            r = session.get(url, timeout=30)
            if r.status_code == 200 and len(r.content) > 500:
                ct = r.headers.get("Content-Type", "image/png").lower()
                ext = "jpg" if ("jpeg" in ct or "jpg" in ct) else "webp" if "webp" in ct else "gif" if "gif" in ct else "png"
                path = Path(f"{save_path_base}.{ext}")
                path.write_bytes(r.content)
                return path, len(r.content)
        except Exception:
            continue
    return None, 0

# ----------------------------------------------------------------------
# 1. Force-close Chrome
# ----------------------------------------------------------------------
print("[DIAG] Closing existing Chrome processes...")
subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
subprocess.run(["taskkill", "/F", "/IM", "chromedriver.exe"], capture_output=True)
time.sleep(2)

# ----------------------------------------------------------------------
# 2. Chrome options
# ----------------------------------------------------------------------
options = uc.ChromeOptions()
options.add_argument(r"--user-data-dir=C:\ChromeSeleniumData")
options.add_argument("--profile-directory=Profile 2")
options.add_argument("--no-first-run")
options.add_argument("--no-default-browser-check")
options.add_argument("--disable-features=ProfilePicker,WelcomeExperience")
options.add_argument("--start-fullscreen")
options.add_argument("--disable-session-crashed-bubble")
options.add_argument("--disable-restore-session-state")
options.add_argument("--hide-crash-restore-bubble")
options.add_argument("--disable-blink-features=AutomationControlled")
options.add_argument("--disable-dev-shm-usage")
options.add_argument("--no-sandbox")

print("[DIAG] Starting Chrome...")
try:
    driver = uc.Chrome(options=options, version_main=158)
    driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    print("[DIAG] ✅ Chrome session created.")
except Exception as e:
    print("[DIAG] ❌ Chrome launch failed:", e)
    raise SystemExit(1)

wait = WebDriverWait(driver, 60)

# ----------------------------------------------------------------------
# 3. Navigate + click Create
# ----------------------------------------------------------------------
try:
    print("[DIAG] Opening https://flow.google.com/about ...")
    driver.get("https://flow.google.com/about")
    human_pause(1.0, 2.0, "page settling")

    create_btn = wait.until(EC.element_to_be_clickable((
        By.XPATH, "//*[self::a or self::button][contains(., 'Create with Google Flow')]"
    )))
    human_click(driver, create_btn, "Create with Google Flow")

    wait.until(lambda d: "accounts.google.com" in d.current_url or "flow.google.com" in d.current_url)
    print("[DIAG] Current URL:", driver.current_url)
except TimeoutException:
    print("[DIAG] ❌ Timeout on landing page.")
    driver.save_screenshot("landing_timeout.png")
    raise SystemExit(1)

# ----------------------------------------------------------------------
# 4. Sign-in if needed
# ----------------------------------------------------------------------
if "accounts.google.com" in driver.current_url:
    print("[DIAG] Sign-in page detected. Logging in...")
    try:
        email_field = wait.until(EC.presence_of_element_located((By.ID, "identifierId")))
        ActionChains(driver).move_to_element(email_field).perform()
        human_pause(0.6, 1.4, "focus email")
        human_type(email_field, GOOGLE_EMAIL)

        next_btn = wait.until(EC.element_to_be_clickable((By.XPATH, '//*[@id="identifierNext"]/div/button')))
        human_click(driver, next_btn, "Email Next")

        pwd_field = wait.until(EC.element_to_be_clickable((By.NAME, "password")))
        ActionChains(driver).move_to_element(pwd_field).perform()
        human_pause(0.6, 1.4, "focus password")
        human_type(pwd_field, GOOGLE_PASSWORD)

        pwd_next = wait.until(EC.element_to_be_clickable((By.XPATH, '//*[@id="passwordNext"]/div/button')))
        human_click(driver, pwd_next, "Password Next")

        wait.until(lambda d: "flow.google.com" in d.current_url or "accounts.google.com/challenge" in d.current_url)
        print("[DIAG] Current URL after login:", driver.current_url)
    except TimeoutException:
        print("[DIAG] ❌ Sign-in timeout.")
        driver.save_screenshot("signin_timeout.png")
        raise SystemExit(1)

if "accounts.google.com/challenge" in driver.current_url:
    print("[DIAG] ❌ Manual verification required.")
    driver.save_screenshot("challenge.png")
    input("Press Enter to close...")
    driver.quit()
    raise SystemExit(1)

# ----------------------------------------------------------------------
# 5. STEP 1 – New project
# ----------------------------------------------------------------------
print("[DIAG] STEP 1: Looking for 'New project' button...")
new_project_locators = [
    (By.XPATH, "//button[contains(normalize-space(.), 'New project')]"),
    (By.XPATH, "//*[@role='button'][contains(normalize-space(.), 'New project')]"),
    (By.XPATH, "//button[@aria-label='New project']"),
    (By.XPATH, "//button[contains(@aria-label, 'New project')]"),
]
new_project_btn = None
for by, val in new_project_locators:
    try:
        new_project_btn = WebDriverWait(driver, 20).until(EC.element_to_be_clickable((by, val)))
        print(f"[DIAG] ✅ Found 'New project' via {by}={val}")
        break
    except TimeoutException:
        continue

if not new_project_btn:
    print("[DIAG] ❌ Could not find 'New project' button.")
    driver.save_screenshot("new_project_not_found.png")
    raise SystemExit(1)

human_click(driver, new_project_btn, "New project")
print("[DIAG] Waiting for project page...")
human_pause(2.0, 3.0, "project page load")

# ----------------------------------------------------------------------
# 6. Main loop: one paste + one generation per prompt
# ----------------------------------------------------------------------
session = requests.Session()
for c in driver.get_cookies():
    session.cookies.set(c["name"], c["value"])

all_downloads = []
seen_media_ids = set()
failed_prompts = []
total = len(IMAGE_PROMPTS)

for p_idx, prompt_text in enumerate(IMAGE_PROMPTS, start=1):
    print(f"\n[DIAG] ═══════════ PROMPT {p_idx}/{total} ═══════════")
    print(f"[DIAG] {prompt_text[:80]}{'...' if len(prompt_text) > 80 else ''}")

    try:
        # --- A. Ensure settings: 1:1, x1 ---
        if not ensure_settings(driver):
            print(f"[DIAG] ❌ Could not configure settings for prompt {p_idx}. Skipping.")
            failed_prompts.append((p_idx, "settings"))
            continue

        # --- B. Find prompt editor ---
        prompt_box = None
        for by, val in [
            (By.CSS_SELECTOR, 'div[role="textbox"][contenteditable="true"][aria-label="What do you want to create?"]'),
            (By.CSS_SELECTOR, 'div.ProseMirror[contenteditable="true"]'),
            (By.CSS_SELECTOR, 'div[contenteditable="true"][aria-multiline="true"]'),
        ]:
            try:
                prompt_box = WebDriverWait(driver, 15).until(EC.element_to_be_clickable((by, val)))
                break
            except TimeoutException:
                continue

        if not prompt_box:
            print(f"[DIAG] ❌ Prompt editor not found for prompt {p_idx}. Skipping.")
            driver.save_screenshot(f"prompt_editor_missing_p{p_idx:02d}.png")
            failed_prompts.append((p_idx, "editor_not_found"))
            continue

        # --- C. Paste the prompt (waits 2s after paste) ---
        if not paste_prompt(driver, prompt_text, prompt_box, wait_after=PASTE_WAIT):
            print(f"[DIAG] ❌ Could not paste prompt {p_idx}. Skipping.")
            driver.save_screenshot(f"prompt_paste_fail_p{p_idx:02d}.png")
            failed_prompts.append((p_idx, "prompt_paste"))
            continue

        # --- D. Final 2s wait before clicking Start generation ---
        print("[DIAG]   ⏸ Final 2s wait before Start generation...")
        time.sleep(2.0)

        # --- E. Snapshot existing image IDs ---
        before_ids = get_current_media_ids(driver)
        print(f"[DIAG]   Images already in project: {len(before_ids)}")

        # --- F. Click Start generation ---
        start_btn = WebDriverWait(driver, 20).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "button[aria-label='Start generation']"))
        )
        human_click(driver, start_btn, "Start generation")

        # --- G. Wait for new image(s) ---
        new_ids = wait_for_new_images(driver, before_ids, IMAGES_PER_PROMPT)
        if not new_ids:
            print(f"[DIAG] ❌ No new image appeared for prompt {p_idx}.")
            driver.save_screenshot(f"no_image_p{p_idx:02d}.png")
            failed_prompts.append((p_idx, "no_image"))
            continue

        # --- H. Download new images ---
        human_pause(1.5, 3.0, "let render settle")
        all_imgs = driver.find_elements(By.CSS_SELECTOR, "img.image")
        for img in all_imgs:
            mid = img.get_attribute("data-media-id")
            if not mid or mid not in new_ids or mid in seen_media_ids:
                continue
            src = img.get_attribute("src")
            if not src:
                continue
            saved, size = download_image(
                session, src, DOWNLOAD_DIR / f"flow_p{p_idx:02d}_{mid}"
            )
            if saved:
                print(f"[DIAG]   ✅ Saved {saved.name} ({size/1024:.0f} KB)")
                all_downloads.append(saved)
                seen_media_ids.add(mid)
            human_pause(0.3, 0.8)

        print(f"[DIAG]   Prompt {p_idx} complete.")

    except Exception as e:
        print(f"[DIAG] ❌ Prompt {p_idx} failed with exception: {e}")
        driver.save_screenshot(f"prompt_p{p_idx:02d}_exception.png")
        failed_prompts.append((p_idx, f"exception: {e}"))

    if p_idx < total:
        human_pause(3.0, 6.0, "between prompts")

# ----------------------------------------------------------------------
# 7. Summary
# ----------------------------------------------------------------------
print("\n" + "=" * 60)
print(f"[SUMMARY] Generated {len(all_downloads)}/{total} image(s)")
print(f"[SUMMARY] Location: {DOWNLOAD_DIR}")
for p in all_downloads:
    print(f"          - {p.name}")
if failed_prompts:
    print(f"[SUMMARY] ⚠️ {len(failed_prompts)} prompt(s) failed:")
    for idx, reason in failed_prompts:
        print(f"          - Prompt {idx:02d}: {reason}")
print("=" * 60)

driver.save_screenshot("flow_after_all_prompts.png")
input("Press Enter to close Chrome...")
driver.quit()