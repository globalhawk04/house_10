import os
import time
import json
import hashlib
import logging
import requests
import praw
from textblob import TextBlob
from datetime import datetime
from dotenv import load_dotenv
from bs4 import BeautifulSoup

# Google API
from googleapiclient.discovery import build

# Selenium (Headless)
from selenium import webdriver
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager

# Configure Logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("D10_WarRoom")

# Load Environment Variables
load_dotenv()

# ==========================================
# 📋 CANDIDATE ROSTER (DISTRICT 10)
# ==========================================
CANDIDATES = [
    {"name": "Rob Altman", "url": "https://altmanfortexas.com/", "party": "DEM"},
    {"name": "Ben Bius", "url": "https://ben4congress.com/", "party": "REP"},
    {"name": "Robert Brown", "url": "https://brownfortexas.com/", "party": "UNK"},
    {"name": "Jenny Garcia Sharon", "url": "https://jennygarciasharon.com/", "party": "UNK"},
    {"name": "Chris Gober", "url": "https://chrisgober.com/", "party": "REP"},
    {"name": "Brandon Hawbaker", "url": "https://brandonhawbaker.com/", "party": "UNK"},
    {"name": "Christopher Hurt", "url": None, "party": "UNK"}, # No site found
    {"name": "Jessica Karlsruher", "url": "https://jessicakforcongress.com/", "party": "UNK"},
    {"name": "Kara King", "url": "https://karakingforcongress.com/", "party": "UNK"},
    {"name": "Joshua Ross Lovell", "url": None, "party": "UNK"}, # No site found
    {"name": "Scott MacLeod", "url": "https://scott4tx.com/", "party": "UNK"},
    {"name": "Carl Segan", "url": "https://carlseganforcongress.com/", "party": "UNK"},
    {"name": "Phil Suarez", "url": "https://philfortx.com/", "party": "UNK"},
    # Added Incumbent for Context
    {"name": "Michael McCaul", "url": "https://mccaul.house.gov/", "party": "REP (Incumbent)"}
]

class District10Monitor:
    def __init__(self):
        self.output_dir = os.path.join(os.getcwd(), f"war_room_{datetime.now().strftime('%Y%m%d_%H%M')}")
        self.hash_dir = os.path.join(os.getcwd(), "site_hashes") # Permanent storage for diffs
        os.makedirs(self.output_dir, exist_ok=True)
        os.makedirs(self.hash_dir, exist_ok=True)

        # API CLIENTS
        self.google_key = os.getenv("GOOGLE_API_KEY")
        self.cse_id = os.getenv("SEARCH_ENGINE_ID")
        
        # REDDIT SETUP (Tier 1)
        self.reddit = None
        if os.getenv("REDDIT_CLIENT_ID"):
            self.reddit = praw.Reddit(
                client_id=os.getenv("REDDIT_CLIENT_ID"),
                client_secret=os.getenv("REDDIT_SECRET"),
                user_agent="D10_Intel_Bot/1.0"
            )

        # DATA STORAGE
        self.intel = {}
        for c in CANDIDATES:
            self.intel[c['name']] = {
                "tech_status": "N/A",
                "load_time": 0,
                "site_change": "No Data",
                "news_mentions": [],
                "social_mentions": [],
                "sentiment_score": 0,
                "url": c['url']
            }

    # ==========================================
    # 🛠️ MODULE 1: TECHNICAL & CHANGE DETECTION
    # ==========================================
    def _get_site_hash(self, content):
        """Creates a unique fingerprint of the website text"""
        return hashlib.md5(content.encode('utf-8')).hexdigest()

    def run_tech_audit(self):
        logger.info("🛡️ Starting Technical Audit & Change Detection...")
        
        # Setup Selenium for Load Times
        opts = Options()
        opts.add_argument('--headless=new')
        opts.add_argument('--no-sandbox')
        driver = webdriver.Chrome(service=ChromeService(ChromeDriverManager().install()), options=opts)
        driver.set_page_load_timeout(15)

        for cand in CANDIDATES:
            name = cand['name']
            url = cand['url']

            if not url:
                self.intel[name]['tech_status'] = "NO WEBSITE"
                continue

            print(f"   ...auditing {name}")
            
            # 1. Load Time (Selenium)
            try:
                driver.get(url)
                navigation_start = driver.execute_script("return window.performance.timing.navigationStart")
                load_event_end = driver.execute_script("return window.performance.timing.loadEventEnd")
                load_time = (load_event_end - navigation_start) / 1000
                self.intel[name]['load_time'] = round(load_time, 2)
                self.intel[name]['tech_status'] = "ONLINE"
            except Exception:
                self.intel[name]['tech_status'] = "ERROR/SLOW"

            # 2. Content Change Detection (Requests + Hashlib)
            try:
                r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=10)
                soup = BeautifulSoup(r.text, 'html.parser')
                # Strip scripts/styles to only hash visible text (reduces false positives)
                for script in soup(["script", "style"]): script.extract()
                text_content = soup.get_text()
                
                current_hash = self._get_site_hash(text_content)
                hash_file = os.path.join(self.hash_dir, f"{name.replace(' ', '_')}.hash")

                if os.path.exists(hash_file):
                    with open(hash_file, 'r') as f: old_hash = f.read()
                    if current_hash != old_hash:
                        self.intel[name]['site_change'] = "🚨 CHANGED"
                        # Update Hash
                        with open(hash_file, 'w') as f: f.write(current_hash)
                    else:
                        self.intel[name]['site_change'] = "Stable"
                else:
                    self.intel[name]['site_change'] = "First Scan (Baseline)"
                    with open(hash_file, 'w') as f: f.write(current_hash)

            except Exception as e:
                self.intel[name]['site_change'] = "Check Failed"

        driver.quit()

    # ==========================================
    # 📰 MODULE 2: NEWS & SENTIMENT (Tier 1)
    # ==========================================
    def run_news_scan(self):
        if not self.google_key: return
        logger.info("🌍 Scanning News Wires & Sentiment...")
        service = build("customsearch", "v1", developerKey=self.google_key)

        for cand in CANDIDATES:
            name = cand['name']
            try:
                # Search for candidate name
                res = service.cse().list(q=f'"{name}" Texas', cx=self.cse_id, num=5).execute()
                items = res.get('items', [])
                
                total_sentiment = 0
                count = 0

                for item in items:
                    title = item.get('title', '')
                    snippet = item.get('snippet', '')
                    
                    # Sentiment (TextBlob)
                    blob = TextBlob(f"{title} {snippet}")
                    score = blob.sentiment.polarity # -1.0 to 1.0
                    total_sentiment += score
                    count += 1
                    
                    self.intel[name]['news_mentions'].append({
                        "title": title,
                        "link": item['link'],
                        "score": round(score, 2)
                    })
                
                if count > 0:
                    self.intel[name]['sentiment_score'] = round(total_sentiment / count, 2)

            except Exception as e:
                logger.error(f"News error for {name}: {e}")

    # ==========================================
    # 👽 MODULE 3: REDDIT LISTENER (Tier 1)
    # ==========================================
    def run_social_scan(self):
        if not self.reddit: return
        logger.info("📡 Listening to Reddit (r/TexasPolitics, r/Austin, etc)...")
        
        target_subs = "TexasPolitics+Austin+Houston+Aggies+Texas+news"
        
        for cand in CANDIDATES:
            name = cand['name']
            # Search Reddit for "Firstname Lastname"
            query = f'"{name}"' 
            
            try:
                for post in self.reddit.subreddit(target_subs).search(query, sort='new', time_filter='month', limit=5):
                    self.intel[name]['social_mentions'].append({
                        "source": f"r/{post.subreddit.display_name}",
                        "text": post.title[:80],
                        "url": f"https://reddit.com{post.permalink}"
                    })
            except Exception:
                pass

    # ==========================================
    # 📊 DASHBOARD GENERATOR
    # ==========================================
    def generate_dashboard(self):
        html_rows = ""
        for cand in CANDIDATES:
            name = cand['name']
            data = self.intel[name]
            
            # Color coding sentiment
            sent_color = "green" if data['sentiment_score'] > 0.1 else "red" if data['sentiment_score'] < -0.1 else "grey"
            
            # Formatting Rows
            news_links = "".join([f"<li><a href='{n['link']}'>{n['title'][:40]}...</a> <small style='color:{'green' if n['score']>0 else 'red'}'>({n['score']})</small></li>" for n in data['news_mentions'][:3]])
            social_links = "".join([f"<li><b>{s['source']}</b>: <a href='{s['url']}'>{s['text']}...</a></li>" for s in data['social_mentions'][:3]])
            
            row_class = "highlight" if data['site_change'] == "🚨 CHANGED" else ""

            html_rows += f"""
            <tr class="{row_class}">
                <td>
                    <b>{name}</b><br>
                    <small>{cand['party']}</small><br>
                    <a href="{data['url']}" target="_blank" style="font-size:10px;">Visit Site</a>
                </td>
                <td>
                    Status: <b>{data['tech_status']}</b><br>
                    Load: {data['load_time']}s
                </td>
                <td style="background: {'#ffebee' if 'CHANGED' in data['site_change'] else 'transparent'}">
                    <b>{data['site_change']}</b>
                </td>
                <td style="color:{sent_color}; font-weight:bold; font-size:1.2em;">
                    {data['sentiment_score']}
                </td>
                <td><ul class="tiny-list">{news_links if news_links else "No recent news"}</ul></td>
                <td><ul class="tiny-list">{social_links if social_links else "No social hits"}</ul></td>
            </tr>
            """

        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>District 10 War Room</title>
            <style>
                body {{ background: #121212; color: #ddd; font-family: sans-serif; padding: 20px; }}
                h1 {{ color: #4facfe; }}
                table {{ width: 100%; border-collapse: collapse; background: #1e1e1e; }}
                th {{ background: #333; padding: 10px; text-align: left; color: #aaa; }}
                td {{ padding: 10px; border-bottom: 1px solid #333; vertical-align: top; }}
                a {{ color: #4facfe; text-decoration: none; }}
                .tiny-list {{ padding-left: 15px; margin: 0; font-size: 11px; }}
                .highlight {{ border-left: 4px solid #f44336; background: #2c1f1f; }}
            </style>
        </head>
        <body>
            <h1>🛡️ TX-10 Election War Room</h1>
            <p>Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
            <table>
                <thead>
                    <tr>
                        <th width="15%">Candidate</th>
                        <th width="10%">Tech Health</th>
                        <th width="10%">Site Changes</th>
                        <th width="5%">Sent.</th>
                        <th width="30%">News (Last 7 Days)</th>
                        <th width="30%">Reddit Chatter (Last 30 Days)</th>
                    </tr>
                </thead>
                <tbody>
                    {html_rows}
                </tbody>
            </table>
        </body>
        </html>
        """
        
        report_path = os.path.join(self.output_dir, "dashboard.html")
        with open(report_path, "w", encoding="utf-8") as f: f.write(html)
        return report_path

if __name__ == "__main__":
    bot = District10Monitor()
    
    # Run Modules
    bot.run_tech_audit()   # Check sites + Detect Changes
    bot.run_news_scan()    # Check Google News
    bot.run_social_scan()  # Check Reddit
    
    # Generate Report
    path = bot.generate_dashboard()
    
    print("\n" + "="*50)
    print(f"✅ WAR ROOM REPORT READY: {path}")
    print("="*50)
