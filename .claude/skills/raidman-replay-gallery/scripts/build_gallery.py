"""Builds a single self-contained HTML page of Tacticus Raidman replays: per battle, the player's character
portraits (with stars, rank and ability levels), the repeatable reward and a link to the replay.

Usage (run with -I so nothing is imported from the current directory):
    python3 -I build_gallery.py <gallery.json>

<gallery.json> describes the page - see ../references/config.md and ../examples/. Battle maps are rendered by
render_boards.ts (needs `npx tsx` and the datamine_tacticus checkout's node_modules; skipped with a message if unavailable). Writes one file,
<out_dir>/index.html, with every image and the font embedded - nothing else to upload. Pillow is used to
shrink the images if it is installed; the font is fetched from Google Fonts at build time (the page links to
it instead if that fails).
"""
import base64
import csv
import datetime
import hashlib
import io
import gzip
import html
import json
import os
import re
import shutil
import sys
import subprocess
import tempfile
import urllib.request

try:
    from PIL import Image
except ImportError:  # images are embedded at full size without it
    Image = None

PORTRAIT_PREFIX = 'ui_image_roundportrait_'
# Rank_N.png is rank N (Stone I-III = 0-2, Iron 3-5, Bronze 6-8, Silver 9-11, Gold 12-14, Diamond 15-17, 18-20 above that).
# Silver III was extracted under a different name; there is no Rank_11.png.
RANK_SPRITE_OVERRIDES = {11: 'IdunTextRRank_11.png'}
# Rarity enum as the replays record it (0-5, Common to Mythic); only these get a halo around the portrait.
HALO_CLASSES = {rarity: f'halo-{rarity}' for rarity in range(6)}   # every rarity gets a halo; colours come from QUEST_TIERS (halo_css)

# StarLevel runs 0-14 over five star slots: levels 1-5 are gold stars, 6-10 turn them red one at a
# time, 11-14 blue. Only the stars of the current colour are shown (3 red for level 8), not the
# leftover slots of the previous colour. (Inferred from the star sprites and the "3 or 4 red stars" these units show.)
STAR_SPRITES = {'gold': 'stars.png', 'red': 'star_epic.png', 'blue': 'star_legendary.png',
                # Level 14 (what would be four blue stars) is the mythic wings emblem instead.
                'wings': 'ui_icon_star_mythic_large_01.png'}
STAR_SLOTS = 5


def star_icons(star_level):
    """[(colour, count)] to draw for a star level: one colour, left to right."""
    if star_level <= 0:
        return []
    if star_level <= STAR_SLOTS:
        return [('gold', star_level)]
    if star_level <= 2 * STAR_SLOTS:
        return [('red', star_level - STAR_SLOTS)]
    if star_level >= 14:
        return [('wings', 1)]
    return [('blue', star_level - 2 * STAR_SLOTS)]


# Look borrowed from tacticus-raidman.com's own theme tokens (dark zinc surfaces, faint white borders, blue accent,
# Chakra Petch), read from its stylesheet - not from the rendered page.
NOTICE_CSS = (".low-label{margin:0 0 10px;text-align:center;font-weight:700;letter-spacing:.06em;text-transform:uppercase;font-size:13px;color:var(--muted)}"
              ".notice{margin:12px 0 0;max-width:960px;text-align:center;line-height:1.55;font-size:15px}"
              ".notice .hl{font-weight:700;text-decoration:underline;text-underline-offset:3px;white-space:nowrap}"
              ".notice i{display:inline-block;width:24px;height:20px;margin-right:5px;vertical-align:-4px;"
              "background-size:contain;background-repeat:no-repeat;background-position:center}")
BANNER_CSS = (".banner{margin:0 0 20px;padding:12px 18px;border:1px solid var(--accent);border-radius:var(--radius);background:var(--card);font-size:17px;text-align:center}"
              ".banner[hidden],.banner .copied[hidden]{display:none}.banner{cursor:pointer}.banner .pill{display:flex;width:fit-content;align-items:center;gap:22px;margin:8px auto 0;padding:2px 14px;vertical-align:middle;border:1px solid var(--border);border-radius:999px;background:rgba(255,255,255,.06);font-size:14px;font-weight:600}.banner .rw{display:inline-flex;align-items:center;gap:4px}.banner .sh{position:relative;display:inline-block;width:30px;height:27px}.banner .sh img,.banner .sh i{position:absolute}.banner .sh>:first-child{inset:0;width:100%;height:100%}.banner .sh .sp{width:18px;height:18px;left:6px;top:4.5px;border-radius:50%}.banner .rw>img,.banner .rw>i{width:22px;height:22px;object-fit:contain}.banner .copied{color:var(--accent)}.banner b{color:var(--accent);letter-spacing:.06em}")
REFERRAL_CODE = 'DUG-38-VAT'
REFERRAL_CSS = (
    '/*ref*/.referral{margin:0 0 20px;background:var(--card);border:1px solid var(--border);border-radius:var(--radius);max-width:420px}'
    '.referral:hover,.referral[open]{border-color:#ffc107}'
    '.referral>summary{display:flex;align-items:center;gap:10px;padding:8px 14px;cursor:pointer;list-style:none;font-size:14px}'
    '.referral>summary::-webkit-details-marker{display:none}'
    '.referral>summary::after{content:"\\25B8";margin-left:auto;color:var(--muted)}.referral[open]>summary::after{content:"\\25BE"}'
    '.referral .rl{font-size:11px;font-weight:600;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}'
    '.referral .rc,.referral li b{cursor:copy}.referral .rc{font-weight:700;letter-spacing:.12em;color:#ffc107}'
    '.referral ol{margin:0;padding:4px 16px 14px 44px;display:flex;flex-direction:column;gap:8px;font-size:15px;line-height:1.4}'
    '.referral li::marker{color:var(--muted)}.referral li b{color:#ffc107;letter-spacing:.08em}'
    '.copied-pill{position:fixed;left:50%;bottom:28px;transform:translateX(-50%);padding:8px 18px;border-radius:999px;background:#ffc107;color:#111;'
    'font-size:14px;font-weight:700;box-shadow:0 4px 18px rgba(0,0,0,.5);pointer-events:none;z-index:10}.copied-pill[hidden]{display:none}/*endref*/')
REFERRAL_HTML = (
    f'<!--ref--><details class="referral"><summary><span class="rl">Referral code</span><span class="rc" title="Click to copy">{REFERRAL_CODE}</span></summary>'
    '<ol><li>Go to the Home Screen</li><li>Gear icon &gt; open Settings</li><li>Press &ldquo;REFER A FRIEND&rdquo;</li>'
    f'<li>Referral Code: <b title="Click to copy">{REFERRAL_CODE}</b></li></ol></details><span class="copied-pill" hidden>Code copied</span>'
    '<script>(function(){var pill=document.querySelector(".copied-pill"),t;'
    'function done(){pill.hidden=false;clearTimeout(t);t=setTimeout(function(){pill.hidden=true},1600)}'
    'function copy(code){if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(code).then(done,fallback)}else fallback();'
    'function fallback(){var a=document.createElement("textarea");a.value=code;a.style.position="fixed";a.style.opacity="0";document.body.appendChild(a);a.select();'
    'try{document.execCommand("copy")}catch(e){}a.remove();done()}}'
    'document.querySelectorAll(".referral .rc,.referral li b").forEach(function(el){el.addEventListener("click",function(e){e.preventDefault();e.stopPropagation();copy(el.textContent)})})})()</script><!--endref-->')


VIEWER_MQ = '(min-width:1000px) and (pointer:fine)'   # desktop with a mouse: split view; anything else: Raidman in a new tab
VIEWER_CSS = (
    '/*view*/.newtab{position:relative;z-index:2;flex:none;align-self:center;padding:2px 8px;border:1px solid var(--border);border-radius:999px;'
    'font-size:12px;color:var(--muted);text-decoration:none;white-space:nowrap}.newtab:hover{color:var(--accent);border-color:var(--accent)}'
    '#viewer{display:none}'
    '@media ' + VIEWER_MQ + '{'
    'body.viewing{display:flex;height:100vh;overflow:hidden}'
    'body.viewing>main{flex:0 0 560px;width:560px;max-width:none;margin:0;overflow-y:auto}'
    'body.viewing #viewer{display:flex;flex:1;min-width:0;flex-direction:column;border-left:1px solid var(--border)}'
    '#viewer .vbar{display:flex;align-items:center;gap:12px;padding:8px 14px;background:var(--card);border-bottom:1px solid var(--border);font-size:14px}'
    '#viewer .vtitle{flex:1;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
    '#viewer .vbar a{color:var(--muted);text-decoration:none;white-space:nowrap}#viewer .vbar a:hover{color:var(--accent)}'
    '#viewer .vclose{background:none;border:0;color:var(--muted);font-size:18px;cursor:pointer}#viewer .vclose:hover{color:var(--fg)}'
    '#viewer iframe{flex:1;width:100%;border:0;background:#fff}'
    '.card.viewing-now{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent)}}/*endview*/')
VIEWER_HTML = (
    '<!--view--><aside id="viewer"><div class="vbar"><span class="vtitle"></span>'
    '<a class="vopen" target="_blank" rel="noopener">Open in new tab &#8599;</a><button class="vclose" title="Close">&#10005;</button></div>'
    '<iframe title="Raidman replay" allow="fullscreen"></iframe></aside>'
    '<script>(function(){var mq=window.matchMedia("' + VIEWER_MQ + '"),v=document.getElementById("viewer"),f=v.querySelector("iframe"),cur=null;'
    'function close(){document.body.classList.remove("viewing");f.removeAttribute("src");if(cur)cur.classList.remove("viewing-now");cur=null}'
    'v.querySelector(".vclose").onclick=close;'
    'document.addEventListener("keydown",function(e){if(e.key==="Escape"&&document.body.classList.contains("viewing"))close()});'
    'document.querySelector("main").addEventListener("click",function(e){'
    'var a=e.target.closest("a[href^=\\"https://tacticus-raidman.com/\\"]");'
    'if(!a||a.classList.contains("newtab")||!mq.matches||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey||e.button)return;'
    'e.preventDefault();var card=a.closest(".card"),t=card&&card.querySelector(".card-title");'
    'if(cur)cur.classList.remove("viewing-now");cur=card;if(card)card.classList.add("viewing-now");'
    'v.querySelector(".vtitle").textContent=t?t.textContent:"Replay";v.querySelector(".vopen").href=a.href;'
    'document.body.classList.add("viewing");if(f.getAttribute("src")!==a.href)f.src=a.href});'
    'mq.addEventListener("change",function(){if(!mq.matches)close()})})()</script><!--endview-->')


def add_viewer(page):
    """On a page whose cards link to Raidman replays: desktop opens a replay in a side panel (an iframe next to a narrowed
    list), every card gets an "open in new tab" button, and phones/tablets open Raidman in a new tab. Replaces an earlier copy."""
    page = re.sub(r'<!--view-->.*?<!--endview-->', '', page, flags=re.S)
    page = re.sub(r'/\*view\*/.*?/\*endview\*/', '', page, flags=re.S)
    page = re.sub(r'<a class="newtab"[^>]*>.*?</a>', '', page)
    if 'href="https://tacticus-raidman.com/' not in page:
        return page

    def targeted(match):   # every Raidman link opens a new tab unless the split view takes it
        tag = re.sub(r' target="[^"]*"| rel="[^"]*"', '', match.group(0))
        return tag[:-1] + ' target="_blank" rel="noopener">'
    page = re.sub(r'<a [^>]*href="https://tacticus-raidman\.com/[^"]*"[^>]*>', targeted, page)
    page = re.sub(r'(<a class="card-title" href="(https://tacticus-raidman\.com/[^"]*)"[^>]*>.*?</a>)',
                  lambda m: m.group(1) + f'<a class="newtab" href="{m.group(2)}" target="_blank" rel="noopener" title="Open in a new tab">&#8599; New tab</a>', page)
    page = page.replace('</style>', VIEWER_CSS + '</style>', 1)
    return page.replace('</body>', VIEWER_HTML + '</body>', 1)


def add_referral(page):
    """Put the referral card under the page's <header> and its CSS in the first <style>, replacing any earlier copy."""
    page = re.sub(r'<!--ref-->.*?<!--endref-->', '', page, flags=re.S)
    page = re.sub(r'/\*ref\*/.*?/\*endref\*/', '', page, flags=re.S)
    page = page.replace('</header>', '</header>' + REFERRAL_HTML, 1)
    return page.replace('</style>', REFERRAL_CSS + '</style>', 1)


PAGE_CSS = """
:root{--bg:oklch(14.1% .005 285.8);--card:oklch(21% .006 285.9);--border:oklch(100% 0 0/.1);--fg:oklch(98.5% 0 0);
  --muted:oklch(70.5% .015 286);--accent:oklch(70% .17 255);--radius:.625rem}
*{box-sizing:border-box}
i{display:block;flex:none;background:center/contain no-repeat}
body{margin:0;background:var(--bg);color:var(--fg);font-family:'Chakra Petch',ui-sans-serif,system-ui,sans-serif}
main{max-width:1100px;margin:0 auto;padding:32px 20px 48px}
header{margin-bottom:24px}
.lead{margin:12px 0 0;line-height:1.55;font-size:15px}.lead a{color:var(--accent)}
h1{margin:0;font-size:28px;font-weight:700;letter-spacing:.02em}
h1 .by{font-size:16px;font-weight:500;color:var(--muted);letter-spacing:0}
.roster{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:18px 20px;margin-bottom:24px;
  display:flex;flex-direction:column;align-items:center;gap:14px}
.roster.extra{margin-top:-8px}
.roster .team{flex-wrap:wrap;row-gap:12px;align-items:flex-start}
.pair{display:flex;align-items:flex-start;gap:4px}
.arrow{align-self:flex-start;margin-top:36px;font-size:22px;line-height:1;color:var(--tier,#e8833a);font-weight:700}
.promo{display:flex;flex-direction:column;align-items:center;gap:4px;margin-bottom:6px}
.promo-label{font-size:12px;font-weight:600;letter-spacing:.14em;text-transform:uppercase;color:var(--muted)}
.promo-code{font-size:30px;font-weight:700;letter-spacing:.18em;color:#ffc107;padding:6px 22px;border:2px dashed #ffc107;border-radius:12px;
  background:rgba(255,193,7,.08);box-shadow:0 0 18px -6px #ffc107;user-select:all;cursor:copy}
.promo-note{margin-top:4px;font-size:14px;font-weight:500;color:var(--fg)}
.roster-note{margin:-6px 0 0;font-size:12px;color:var(--muted)}
.intro{margin:0;max-width:760px;text-align:center;line-height:1.55;color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(480px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:14px 20px 18px;
  display:flex;flex-direction:column;gap:14px;transition:border-color .15s;color:inherit;text-decoration:none}
.tier{margin-top:28px;--tier:var(--border)}
.tier h2{margin:0 0 12px;font-size:18px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--tier)}

.card.tiered{border:1.5px solid var(--tier);box-shadow:0 0 10px -3px var(--tier)}
.card:hover{box-shadow:0 0 14px -2px var(--tier)}
.card{position:relative}
.card-title::after{content:'';position:absolute;inset:0;z-index:1}
.map-open{position:absolute;opacity:0;pointer-events:none}
.map-thumb{position:relative;z-index:2;flex:none;cursor:zoom-in;border:1px solid var(--border);border-radius:6px;overflow:hidden;line-height:0}
.map-thumb:hover{border-color:var(--fg)}
.map-thumb i{width:54px;aspect-ratio:var(--ar)}
.lb{display:none;position:fixed;inset:0;z-index:50;background:rgba(0,0,0,.88);flex-direction:column;align-items:center;justify-content:center;gap:10px;padding:16px;cursor:zoom-out}
.map-open:checked ~ .lb{display:flex}
.lb i{height:min(84vh,calc((100vw - 32px) / var(--ar)));aspect-ratio:var(--ar);border-radius:8px;box-shadow:0 8px 40px #000}
.lb-cap{color:#ddd;font-size:13px;text-align:center}
.bonuses{margin:0;padding:10px 0 0;border-top:1px solid var(--border);list-style:none;font-size:13px;color:var(--muted);display:flex;flex-direction:row;flex-wrap:wrap;gap:6px 22px}
.bonuses li{display:flex;align-items:center;gap:6px}
.bonuses li.unmet .req{text-decoration:line-through;text-decoration-thickness:2px;text-decoration-color:#e53935;opacity:.7}
.bonuses li.unmet b{text-decoration:line-through;text-decoration-color:#e53935;opacity:.7}
.bonuses li.unmet .restrict{opacity:.5}
.bonuses .why{color:#ff8a80;font-size:12px}
.warn{display:inline-block;white-space:nowrap;font-size:12px;font-weight:600;color:#ffb4a9;background:#5a1d1a;border:1px solid #e53935;border-radius:999px;padding:1px 9px}
.bonuses b{color:var(--tier,var(--fg))}
.restrict{position:relative;flex:none;width:28px;height:28px}.restrict i{width:28px;height:28px}
.restrict.no::after{content:'\\00d7';position:absolute;right:-3px;bottom:-3px;width:13px;height:13px;border-radius:50%;background:#e53935;
  border:1px solid #1a1a1a;color:#fff;font:700 12px/11px sans-serif;text-align:center}
.card-head{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);align-items:center;gap:12px;min-height:56px;padding-bottom:10px;border-bottom:1px solid var(--border)}
.card-head .head-left{grid-column:1;display:flex;align-items:center;gap:12px;min-width:0}.card-head .warn{grid-column:2;justify-self:center}.card-head .reward,.card-head .reward-text{grid-column:3;justify-self:end}
.card-title{color:var(--fg);font-size:17px;font-weight:600;text-decoration:none;white-space:nowrap}
.reward{position:relative;flex:none}
.reward i{position:absolute}
.reward.shard{width:60px;height:53px}.reward.shard>i:first-child{inset:0;width:100%;height:100%}
.reward .shard-portrait{width:36px;height:36px;left:12px;top:8.5px;border-radius:50%}
.reward.upgrade{width:52px;height:52px}
.reward .up-bg{inset:3px;width:46px;height:46px}
.reward .up-icon{inset:8px;width:36px;height:36px}
.reward .up-frame{inset:0;width:100%;height:100%}
.reward-text{font-size:12px;color:var(--muted)}
.card:hover .card-title{color:var(--accent)}
.team{display:flex;flex-wrap:wrap;justify-content:center;gap:12px 16px}
.unit{display:flex;flex-direction:column;align-items:center;gap:3px}
.unit i{width:64px;height:64px}
.pic{position:relative;width:64px;height:64px}
.unit i.rank{position:absolute;left:-12px;bottom:-5px;width:34px;height:31px;filter:drop-shadow(0 1px 2px rgba(0,0,0,.7))}
.abilities{margin-top:3px;display:flex;justify-content:center;gap:6px;font-size:13px;font-weight:600;color:var(--muted)}
.ability{display:flex;flex-direction:column;align-items:center;width:34px}.ability i{width:32px;height:32px}
.stars{display:flex;justify-content:center;width:100%;height:14px}.stars i{width:13px;height:13px}.stars i.wings{width:42px;height:15px}
.pups{position:absolute;top:0;right:-6px;z-index:1;display:flex;flex-direction:column;gap:2px}
.pic .pups i{width:18px;height:18px;filter:drop-shadow(0 1px 2px rgba(0,0,0,.8))}
.card.powerups{grid-column:1 / -1;border:1.5px dashed #ffc107;background:rgba(255,193,7,.06);box-shadow:0 0 14px -6px #ffc107;align-items:center;gap:12px;padding:14px 20px}
.card.powerups:hover{box-shadow:0 0 14px -6px #ffc107}
.card.distractions{grid-column:1 / -1;border:1.5px dashed #e53935;background:rgba(229,57,53,.05)}
.card.distractions:hover{box-shadow:0 0 14px -6px #e53935}
.distract-for{font-size:13px;color:#9aa4b2;white-space:nowrap}
.attempts{display:flex;flex-direction:column;gap:10px;padding-top:12px}
.attempt{display:flex;align-items:center;gap:16px;color:var(--fg);text-decoration:none;border:1px solid var(--border);border-radius:10px;padding:8px 14px}
.attempt:hover{border-color:#e53935}
.card.multi .card-title::after{display:none}
.replay-links{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:8px;padding:4px 0 12px}
.replay-links-n{font-size:12px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);margin-right:6px}
.replay-pill{color:var(--fg);text-decoration:none;border:1px solid var(--border);border-radius:999px;padding:5px 14px;font-size:13px;font-weight:600}
.replay-pill .bolt{margin-left:5px;vertical-align:-3px}
.replay-pill:hover{border-color:var(--accent);color:var(--accent)}
.replay-note{white-space:pre-line;margin:0 0 12px;text-align:center;font-size:13px;line-height:1.5;color:var(--muted)}
.attempt-n{flex:none;width:84px;font-size:12px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:#ff8a80}
.attempt .team{flex:1;justify-content:center}
@media (max-width:540px){.attempt{flex-direction:column;gap:6px}.attempt-n{width:auto}}
.token-badge{display:inline-flex;align-items:center;gap:5px;flex:none;white-space:nowrap;font-size:12px;font-weight:600;color:#ffc107;background:rgba(255,193,7,.1);border:1px solid #ffc107;border-radius:999px;padding:1px 10px 1px 4px}
.token-badge i{width:20px;height:20px}
.tier.cleanup{margin-top:48px;padding-top:24px;border-top:2px dashed #ffc107}
.tier.cleanup h2.cleanup-title{display:flex;align-items:center;gap:14px;margin:0 0 16px;font-size:30px;color:#ffc107}
.cleanup-title i{width:48px;height:48px}
.token-note{display:flex;align-items:center;gap:12px;margin:0 0 24px;padding:12px 16px;border:1.5px dashed #ffc107;border-radius:var(--radius);background:rgba(255,193,7,.06);line-height:1.5;font-size:14px}
.token-note i{width:36px;height:36px}
.powerups h3{margin:0;font-size:14px;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:#ffc107}
.pk-list{display:flex;flex-wrap:wrap;justify-content:center;gap:12px 36px}
.pk{display:flex;align-items:center;gap:10px;color:var(--fg);font-size:16px;font-weight:600}
.pk i{width:44px;height:44px}
.pk i.pk-unit{width:52px;height:52px;border-radius:50%}
.pk .pk-arrow{font-size:26px;line-height:1;color:#ffc107;font-weight:700}
.missing{width:64px;font-size:10px;word-break:break-all;color:#e88}
.body{display:flex;flex-direction:column;gap:14px}
.rows .grid{grid-template-columns:minmax(0,1fr)}
@media (max-width:640px){.card-head{grid-template-columns:minmax(0,1fr) auto}.card-head .warn{grid-column:1 / -1;grid-row:2;justify-self:center}.card-head .reward,.card-head .reward-text{grid-column:2;grid-row:1}}
@media (max-width:540px){.card-title{white-space:normal}.grid{grid-template-columns:minmax(0,1fr)}.team{gap:12px 8px}.card{padding:12px 14px 14px}}
"""


def load_terms(i2_path):
    """Term -> English text from an I2Languages_en*.json. Empty if no path is configured."""
    if not i2_path:
        return {}
    data = json.load(open(os.path.expanduser(i2_path)))
    return {t['Term']: t['Languages'][0] for t in data['mSource']['mTerms'] if t.get('Languages')}


def objective_text(terms, objective):
    """(short name, full description) of a battle's bonus objective, in the game's words where it has them.
    NotTrait/NotFaction/NotDamageType/MaxHits/UseNoSummons/... use the legendary-event objective terms (name) and the
    linear-hero-event tooltip (description); NoDamageTakenByAnyHero has no term in the dump, so that wording is ours."""
    kind, target, score = objective.get('ObjectiveType'), str(objective.get('ObjectiveTarget')), objective.get('Score')
    values = {
        'TRAIT_NAME': terms.get(f'Traits/{target}_Name', target),
        'FACTION_NAME': terms.get(f'UnitDetails/Faction_{target}', target),
        'DAMAGE_TYPE': re.sub(r' Damage$', '', terms.get(f'S/{target}_Dmg', target)),
        'HITS': target, 'AMOUNT': str(score), 'ASTERISK': '',
    }

    def fill(text):
        text = re.sub(r'<[^>]+>', '', text)
        text = re.sub(r'\{\[(\w+)\]\}', lambda m: values.get(m.group(1), ''), text).strip()
        return re.sub(r'(\d)(Battle Score)', r'\1 \2', text)   # the tag that wrapped "Battle Score" also held the space

    name = terms.get(f'UI/LegendaryEvent_Objective_Name_{kind}')
    description = terms.get(f'UI/LinearHeroEvent_BPP_InfoTooltip_{kind}')
    if kind == 'NoDamageTakenByAnyHero':
        name, description = 'No damage taken', f'Gain +{score} Battle Score by not letting any hero take damage'
    return fill(name or kind), fill(description or kind)


# Sprite for each kind of bonus requirement, and whether it is a restriction (drawn with a small red cross). Traits and damage
# types and factions pick their own icon from the objective's target; anything not found is simply drawn without one.
TRAIT_ICON_OVERRIDES = {   # trait id -> sprite stem, where the sprite isn't ui_icon_trait_<snake_case>_01
    'TerminatorArmour': 'ui_icon_trait_terminator_amour_01',     # (sic) the game's own spelling
    'MkXGravis': 'ui_icon_trait_mk_gravis_01',                    # the sprite drops the "x"
    'SuppressiveFire': 'ui_icon_trait_supressive_fire_01',       # (sic) the game's own spelling
    'WeaverOfFate': 'ui_icon_trait_weavers_of_fate_01',          # the sprite is plural
    'Psyker': 'ui_icon_trait_psychic_01',                        # inferred: no psyker-named trait icon
    'FinalJustice': 'ui_icon_uniteffect_final_vengeance',         # inferred: the trait is shown as "Final Vengeance"; no trait icon
}
OBJECTIVE_ICONS = {   # objective type -> (sprite stem or None, restriction?)
    'UseNoSummons': ('ui_icon_trait_summon_01', True),
    'DoNoHealOrRepair': ('ui_icon_trait_healer_01', True),
    'MaxHits': ('ui_icon_quest_score_hits', False),               # inferred
    'MinHits': ('ui_icon_quest_score_hits', False),               # inferred
    'HasRangedAttack': ('ui_icon_stat_rangedattack_01', False),
    'NoDamageTakenByAnyHero': ('damage', True),                   # the plain damage burst, as the user pointed out
}


def objective_icon(sprite_files, objective):
    """(sprite file name or None, restriction?) for a bonus objective. Restrictions (NotTrait, NotDamageType, NotFaction,
    UseNoSummons, DoNoHealOrRepair) are drawn with a small red cross over the icon of the thing that is banned."""
    kind, target = objective.get('ObjectiveType'), str(objective.get('ObjectiveTarget'))
    snake = re.sub(r'(?<!^)(?=[A-Z])', '_', target).lower()
    if kind in ('NotTrait',):
        stem, restriction = TRAIT_ICON_OVERRIDES.get(target, f'ui_icon_trait_{snake}_01'), True
    elif kind in ('NotDamageType', 'DamageType'):
        stem, restriction = f'ui_icon_damage_profile2_{target}', kind == 'NotDamageType'
    elif kind == 'NotFaction':
        # faction ids and sprite names differ in spelling (Ultramarines / ultramarine, BloodAngels / bloodangels): compare
        # lower-case names with a possible trailing "s" dropped
        wanted = normalize(target).rstrip('s')
        stem = next((f[:-4] for key, f in sprite_files.items() if key.startswith('ui_icon_trait_faction_')
                     and normalize(re.sub(r'^ui_icon_trait_faction_|(_01)?\.png$', '', key)).rstrip('s') == wanted), None)
        restriction = True
    else:
        stem, restriction = OBJECTIVE_ICONS.get(kind, (None, False))
    sprite = sprite_files.get(f'{stem}.png'.lower()) if stem else None
    return sprite, restriction


def load_unit_facts(gameconfig_path):
    """unit id -> what bonus objectives can be checked from the unit alone, read from clientGameConfig.units the way
    extract_character_data.ts does: traits, faction, the damage types it deals (melee weapon, ranged weapon, and the
    `damageProfile*` constants of its active and passive abilities), whether it has a ranged attack, and its hits
    (the ranged attack's if it has one, else the melee attack's - the game's wording for the max/min hits bonuses)."""
    units = json.load(open(gameconfig_path))['clientGameConfig']['units']
    abilities = units['abilities']
    facts = {}
    for unit_id, unit in units['lineup'].items():
        weapons = unit.get('weapons') or []   # machines of war and some NPC entries have none
        damage = {w['DamageProfile'] for w in weapons}
        for ability in list(unit.get('activeAbilities') or []) + list(unit.get('passiveAbilities') or []):
            for key, value in (abilities.get(ability, {}).get('constants') or {}).items():
                if key.startswith('damageProfile') and isinstance(value, str) and value:
                    damage.add(value)
        facts[unit_id] = {'traits': set(unit.get('traits') or []), 'faction': unit.get('FactionId'), 'damage': damage,
                          'ranged': len(weapons) > 1, 'hits': (weapons[-1]['hits'] if len(weapons) > 1 else weapons[0]['hits'] if weapons else None)}
    return facts


def check_objective(objective, lineup, facts, featured=None):
    """(status, violating unit ids) of a bonus objective against the units deployed. Status is "met", "unmet", or
    "assumed" for the ones that depend on what happens in the battle (damage taken, summons, healing) - those would
    need the replay's event log, so they are taken as met rather than guessed at. A unit missing from the config
    can't be judged and is skipped."""
    kind, target = objective.get('ObjectiveType'), str(objective.get('ObjectiveTarget'))
    # The max/min hits bonuses look at the friendly units besides the quest's featured character.
    skip = {featured, f'{featured}_LHE'} if featured and kind in ('MaxHits', 'MinHits') else set()
    known = [(u, facts[u]) for u in lineup if u in facts and u not in skip]
    bad = {
        'NotTrait': lambda f: target in f['traits'],
        'NotFaction': lambda f: f['faction'] == target,
        'NotDamageType': lambda f: target in f['damage'],
        'DamageType': lambda f: target not in f['damage'],
        'HasRangedAttack': lambda f: not f['ranged'],
        'MaxHits': lambda f: f['hits'] is not None and f['hits'] > int(target),
        'MinHits': lambda f: f['hits'] is not None and f['hits'] < int(target),
    }.get(kind)
    if bad is None:
        return 'assumed', []
    violators = [u for u, f in known if bad(f)]
    return ('unmet' if violators else 'met'), violators


def plain_unit_id(unit):
    """Quest units are deployed as e.g. votanChampion_LHE; their portrait and abilities are the plain unit's. (Assumed from
    the quest battles' `deployedUnit`; not yet checked against a real quest replay.)"""
    return unit[:-4] if unit.endswith('_LHE') else unit


def normalize(s):
    return re.sub(r'[^a-z0-9]', '', s.lower())


def load_portraits(sprites_dir):
    """normalized unit name -> sprite filename (the plain `_NN` file wins over copies like `_01 1`)."""
    best = {}
    for f in sorted(os.listdir(sprites_dir)):
        low = f.lower()
        if not (low.startswith(PORTRAIT_PREFIX) and low.endswith('.png')):
            continue
        stem = f[len(PORTRAIT_PREFIX):-4]
        key = normalize(re.sub(r'_\d+( \d+)?$', '', stem))
        is_copy = bool(re.search(r' \d+$', stem))
        if key not in best or (best[key][1] and not is_copy):
            best[key] = (f, is_copy)
    return {k: v[0] for k, v in best.items()}


def rank_sprite(rank):
    return RANK_SPRITE_OVERRIDES.get(rank, f'Rank_{rank}.png')


def load_avatar_ids(gameconfig_path):
    """unit id -> avatar id from clientGameConfig.avatars (`{"avatarId": "ultra_inceptor_01", "condition": "hasUnit",
    "value": "ultraInceptorSgt"}`); the round portrait is ui_image_RoundPortrait_<avatarId>.png. This is how the game
    picks a unit's portrait - the unit id and the portrait name don't always match (ultraInceptorSgt -> ultra_inceptor_01).
    Premium variants are skipped, as extract_character_data.ts does."""
    avatars = json.load(open(gameconfig_path))['clientGameConfig']['avatars']
    result = {}
    for avatar in avatars:
        if avatar.get('condition') == 'hasUnit' and 'premium' not in avatar['avatarId'].lower():
            result.setdefault(avatar['value'], avatar['avatarId'])
    return result


def load_ability_ids(gameconfig_path):
    """unit id -> (active ability id, passive ability id) from clientGameConfig.units.lineup. The replays
    only carry the passive's name (the active is a number), so both come from the config."""
    lineup = json.load(open(gameconfig_path))['clientGameConfig']['units']['lineup']
    return {
        unit: ((cfg.get('activeAbilities') or [None])[0], (cfg.get('passiveAbilities') or [None])[0])
        for unit, cfg in lineup.items()
    }


UPGRADE_RARITIES = {'C': 'common', 'U': 'uncommon', 'R': 'rare', 'E': 'epic', 'L': 'legendary', 'M': 'mythic'}

# An incursion enhancement id is <Type>_<NN> (the GameConfig's mowEvent `enhancements`): its type -> (sprite stem in
# ui_icon_enhancement_<stem>_01.png, name shown). An AddTrait has no name of its own: give the power-up a "name" (the trait's).
POWERUP_TYPES = {
    'HitBoost': ('hitboost', 'Hit Boost'), 'CritBoost': ('critboost', 'Crit Boost'),
    'DamageBoost': ('damage_boost', 'Damage Boost'), 'PierceBoost': ('pierce_boost', 'Pierce Boost'),
    'LifeSteal': ('lifesteal', 'Life Steal'), 'Regeneration': ('regeneration', 'Regeneration'), 'Heal': ('heal', 'Heal'),
    'CritReduction': ('critreduction', 'Crit Reduction'), 'Resurrect': ('resurrect', 'Resurrect'), 'Summons': ('summon', 'Summon'), 'AddTrait': ('add_trait', 'Additional Trait'),
}


def repo_root():
    """The datamine_tacticus checkout (it has hex_map_core.ts and node_modules): $DATAMINE_DIR, else ~/src/datamine_tacticus."""
    root = os.path.expanduser(os.environ.get('DATAMINE_DIR', '~/src/datamine_tacticus'))
    return root if os.path.exists(os.path.join(root, 'hex_map_core.ts')) else None


def render_maps(assets_dir, out_dir, wanted, scale):
    """Render the battle maps for a set of (board id, spawn set) with scripts/render_boards.ts (the repo's hex_map_core:
    board texture cropped to the playable hexes, hex grid, deploy tiles blue, enemy spawns yellow) into out_dir/maps/.
    Returns {(board, spawn set): (relative path, width / height)} for the ones rendered; boards that couldn't be rendered
    are reported and simply get no map. Boards missing from the dump need extracting from a build that has them."""
    root = repo_root()
    npx = shutil.which('npx')
    if not (root and npx and Image):
        print('maps skipped: need the datamine repo (hex_map_core.ts), npx/tsx and Pillow')
        return {}
    maps_dir = os.path.join(out_dir, 'maps')
    os.makedirs(maps_dir, exist_ok=True)
    request_path = os.path.join(out_dir, 'boards.json')
    json.dump([{'board': b, 'spawnSet': n} for b, n in sorted(wanted)], open(request_path, 'w'))
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'render_boards.ts')
    done = subprocess.run([npx, 'tsx', script, assets_dir, maps_dir, request_path, str(scale)],
                          cwd=root, env=dict(os.environ, DATAMINE_DIR=root), capture_output=True, text=True, timeout=600)
    result = next((json.loads(line) for line in reversed(done.stdout.splitlines()) if line.startswith('{')), None)
    if done.returncode != 0 or result is None:
        print('maps skipped: the board renderer failed:', (done.stderr or done.stdout).strip()[-400:])
        return {}
    for problem in result['problems']:
        print(f"map problem, {problem['board']}: {problem['why']}")
    maps = {}
    for name in result['rendered']:
        board, spawn = name.rsplit('_s', 1)
        with Image.open(os.path.join(maps_dir, f'{name}.png')) as img:
            maps[(board, int(spawn))] = (f'maps/{name}.png', round(img.width / img.height, 4))
    return maps


def best_of(records):
    """Highest rank, rarity, star level and ability levels a unit had over its replays - each taken on its own,
    not from one record. A value no replay recorded stays None. Records are [rank, stars, active, passive, rarity]."""
    return [max((r[k] for r in records if r[k] is not None), default=None) for k in range(5)]


def load_source_battles(cfg, gameconfig_path):
    """The ordered battle list the replays' titles index into, or None when cfg['source'] is {"type": "none"}.
    type "campaign": clientGameConfig.battles.campaigns.<any type>[id == source.id].battles
    type "battle_set": clientGameConfig.battles.battleSets[source.id]
    type "linear_hero_event" (a quest): the battles of every tier of the clientGameConfig.liveEvents.idunLiveEventConfigs
        entry whose eventType is linearHeroEvent and whose eventName or unitId is source.id, in tier order; each battle
        gets a `_tier` (the tier's index) and `_pos` (its 1-based position inside the tier).
    type "mow_event" (an incursion: the game calls it a mowEvent, and it is a machine of war's incursion): the battles of one tier (source.tier, a tier `index`) of the
        mowEvent entry's mows[] item whose unitId is source.id. Replay titles are "MachinesOfWar nodeOrBattleIndex: N"
        with N a node of the tier, not a list position: map them with battle_index_map. A replay doesn't say which
        tier it was played on, so source.tier is something the user has to tell you."""
    source = cfg.get('source', {'type': 'none'})
    client = json.load(open(gameconfig_path))['clientGameConfig']
    if source['type'] == 'campaign':
        for campaigns in client['battles']['campaigns'].values():
            for campaign in campaigns:
                if campaign['id'] == source['id']:
                    return campaign['battles']
        sys.exit(f"campaign {source['id']!r} not found in {gameconfig_path}")
    if source['type'] == 'battle_set':
        if source['id'] not in client['battles']['battleSets']:
            sys.exit(f"battle set {source['id']!r} not found in {gameconfig_path}")
        return client['battles']['battleSets'][source['id']]
    if source['type'] == 'linear_hero_event':
        for event in client['liveEvents']['idunLiveEventConfigs']:
            if event.get('eventType') == 'linearHeroEvent' and source['id'] in (event.get('eventName'), event.get('unitId')):
                return [dict(battle, _tier=tier.get('index', t), _pos=k + 1)
                        for t, tier in enumerate(event['tiers']) for k, battle in enumerate(tier['battles'])]
        sys.exit(f"linear hero event {source['id']!r} (an eventName or unitId) not found in {gameconfig_path}")
    if source['type'] == 'mow_event':
        for event in client['liveEvents']['idunLiveEventConfigs']:
            for mow in event.get('mows', []) if event.get('eventType') == 'mowEvent' else []:
                if mow.get('unitId') == source['id']:
                    for tier in mow['tiers']:
                        if tier.get('index') == source['tier']:
                            return [dict(battle, _tier=tier['index'], _pos=k + 1) for k, battle in enumerate(tier['battles'])]
        sys.exit(f"mow event tier {source.get('tier')!r} of {source['id']!r} not found in {gameconfig_path}")
    return None


def source_index(cfg, title):
    """Index into the source battle list for a replay title: cfg['battle_index_map'][title] if given (for titles that
    don't carry the index), else the first group of cfg['battle_index_regex'] plus cfg['battle_index_offset'] (-1 when
    the title's number is 1-based, as for linear hero events)."""
    if title in cfg.get('battle_index_map', {}):
        return int(cfg['battle_index_map'][title])
    return int(re.search(cfg['battle_index_regex'], title).group(1)) + cfg.get('battle_index_offset', 0)


def battle_number(cfg, battles, title):
    """The number shown for a battle. With a source it is the first of cfg['number_keys'] (default battleNr,
    battleId) the source battle has - so bonus battles like campaign 03B don't shift the numbering - else the
    position in the list + 1; without a source it is the regex's number itself."""
    index = source_index(cfg, title)
    if battles is None:
        return index - cfg.get('battle_index_offset', 0)
    for key in cfg.get('number_keys', ['battleNr', 'battleId']):
        found = re.match(r'\d+', str(battles[index].get(key, '')))
        if found:
            return int(found.group())
    return index + 1


# "tiers": "quest": a linear hero event's six tiers are, in order, these rarities (the tier sizes 3/3/5/3/2/1 match
# the Common 1-3 ... Mythic 1 naming players use). Shown highest first. Colours: brown, bronze, silver, gold, cyan, orange.
QUEST_TIERS = [('Common', '#8d6e63'), ('Uncommon', '#cd7f32'), ('Rare', '#c0c0c0'),
               ('Epic', '#ffc107'), ('Legendary', '#00e5ff'), ('Mythic', '#e8833a')]
TIER_PALETTE = ['#ffc107', '#00e5ff', '#e8833a', '#b388ff', '#69f0ae', '#ff6e90']


def tier_defs(cfg, battles):
    """The tier sections: cfg['tiers'] (ascending by 'last' = highest battle number in the tier), or with
    "tiers": "source" one section per `_tier` of the source battles (quest tiers), or none."""
    tiers = cfg.get('tiers')
    if tiers == 'quest':
        indexes = sorted({b['_tier'] for b in battles or [] if '_tier' in b})
        return [{'label': f'{QUEST_TIERS[t][0]} Tier', 'name': QUEST_TIERS[t][0], 'color': QUEST_TIERS[t][1], 'source_tier': t} for t in indexes]
    if tiers == 'source':
        indexes = sorted({b['_tier'] for b in battles or [] if '_tier' in b})
        return [{'label': f'Tier {i + 1}', 'color': TIER_PALETTE[i % len(TIER_PALETTE)], 'source_tier': t} for i, t in enumerate(indexes)]
    return tiers or []


def descending(cfg):
    """Quest pages list the hardest battles first: tiers and the battles within them run high to low."""
    return cfg.get('tiers') == 'quest'


def tier_of(cfg, defs, number, battle=None):
    """(index, tier dict) of the tier a battle falls in, or None. Source tiers use the battle's `_tier`; listed tiers
    use its number (numbers past the last tier land in it)."""
    for i, tier in enumerate(defs):
        if 'source_tier' in tier:
            if battle is not None and battle.get('_tier') == tier['source_tier']:
                return i, tier
        elif number <= tier['last']:
            return i, tier
    return (len(defs) - 1, defs[-1]) if defs and 'source_tier' not in defs[-1] else None


def load_replay(replay_path):
    return json.loads(gzip.decompress(base64.b64decode(open(replay_path).read())))


def recorded_at(data):
    """When the replay was recorded, as .NET ticks. StartingTimestamp is 0 in these files, so this is the
    first message's timestamp; unlike the filename it sorts correctly across days."""
    stamps = [m['Timestamp'] for m in data['Messages'] if m.get('Timestamp')]
    return min(stamps) if stamps else 0


def player_turns(data):
    """How many turns the recorded player took. The event stream carries a counter, `Match_AmountOfTurnsStartedByCurrentPlayer`;
    its highest value is exact (it flagged exactly the two BA Extremis battles the game marked as misses). If a replay
    lacks it, fall back to a lower bound: turns that end by themselves leave no EndTurnMessage, but a unit moves at most
    once a turn, so between two EndTurnMessages there were at least as many turns as the most any one unit moved."""
    counts = [int(c) for message in data['Messages'] for c in re.findall(
        r'Match_AmountOfTurnsStartedByCurrentPlayer:(\d+)', json.dumps(message.get('OutputStream') or ''))]
    if counts:
        return max(counts)
    me = set(data.get('RecordedPlayerIds') or [])
    segments = [{}]
    for message in data['Messages']:
        raw = message['Message'].get('MessageJson')
        if not raw:
            continue
        if '"MoveUnitMessage"' in raw:
            body = json.loads(raw)
            if body.get('Name') == 'MoveUnitMessage':
                segments[-1][body['UnitId']] = segments[-1].get(body['UnitId'], 0) + 1
        elif '"EndTurnMessage"' in raw:
            body = json.loads(raw)
            if body.get('Name') == 'EndTurnMessage' and body.get('PlayerId') in me:
                segments.append({})
    return sum(max([1] + list(moves.values())) for moves in segments)


def bolt_icon(lightning):
    """A small lightning bolt for a replay button: gold for a lightning victory, else greyed and struck through."""
    label = 'Lightning victory' if lightning else 'Not a lightning victory'
    bolt = f'<path d="M9 1 3 9h4l-1 6 7-9H9z" fill="{"#ffc107" if lightning else "#71717a"}"/>'
    cross = '' if lightning else '<path d="M2 2 14 14" stroke="#e53935" stroke-width="2.2" stroke-linecap="round"/>'
    return (f'<svg class="bolt" viewBox="0 0 16 16" width="15" height="15" role="img" aria-label="{label}">'
            f'<title>{label}</title>{bolt}{cross}</svg>')


def player_units(data):
    """[(unit id, rank, star level, active ability level, passive ability level, rarity)] for the recording player's
    units, in the order they were added. Anything the replay doesn't record is None."""
    recorded = set(data['RecordedPlayerIds'])
    ranks = data['MetaData'].get('UnitMetaData', {})
    stats = {u['ConfigId']['PureId']: u for u in data['BattleConfiguration']['Units']}
    units = []
    for m in data['Messages']:
        raw = m['Message'].get('MessageJson') or ''
        if '"AddUnitMessage"' not in raw:
            continue
        msg = json.loads(raw)
        unit = msg['UnitId']
        if msg['PlayerId'] in recorded and unit not in [u[0] for u in units]:
            stat = stats.get(unit, {})
            units.append((unit, ranks.get(unit, {}).get('rank'), stat.get('StarLevel'),
                          stat.get('ActiveAbilityLevel'), stat.get('PassiveAbilityLevel'), stat.get('Rarity')))
    return units


def source_meta(cfg, gameconfig_path):
    """What the source says about who plays and who is fought, for the home page's faction rows:
    {"playable": [faction ids], "enemy": [faction ids], "units": [unit ids]}. A quest (linear_hero_event) lists its
    allowedFactions and the enemyFaction in its trackingAdditionalData; a campaign (Extremis) its requiredUnits (the
    factions and the three characters needed to unlock it); an incursion (mow_event) its mow's allowedFactions."""
    source = cfg.get('source', {})
    client = json.load(open(gameconfig_path))['clientGameConfig']
    meta = {'playable': [], 'enemy': [], 'units': []}
    if source.get('type') == 'linear_hero_event':
        for event in client['liveEvents']['idunLiveEventConfigs']:
            if event.get('eventType') == 'linearHeroEvent' and source['id'] in (event.get('eventName'), event.get('unitId')):
                meta['playable'] = event.get('allowedFactions', [])
                enemy = json.loads(event.get('trackingAdditionalData') or '{}').get('enemyFaction')
                meta['enemy'] = [enemy] if enemy else []
    elif source.get('type') == 'campaign':
        for campaigns in client['battles']['campaigns'].values():
            for campaign in campaigns:
                if campaign['id'] == source['id']:
                    required = campaign.get('unlockConditions', {}).get('requiredUnits', {})
                    meta['playable'], meta['units'] = required.get('allowedFactions', []), required.get('unlockedUnitIds', [])
    elif source.get('type') == 'mow_event':
        for event in client['liveEvents']['idunLiveEventConfigs']:
            for mow in event.get('mows', []) if event.get('eventType') == 'mowEvent' else []:
                if mow.get('unitId') == source['id']:
                    meta['playable'] = mow.get('allowedFactions', [])
    return meta


FACTION_SPRITE_ALIASES = {'sisterhood': 'adeptas', 'leaguesofvotann': 'votann'}   # faction id (lowercase) -> sprite name part


def faction_sprite(faction, sprite_files):
    """The ui_icon_faction_<name>_01.png sprite for a faction id such as DarkAngels or Ultramarines (the sprite names
    drop plurals and apostrophes, and the Sisterhood is "adeptas"), or None."""
    key = FACTION_SPRITE_ALIASES.get(faction.lower(), faction.lower()).rstrip('s')
    for name in sprite_files:
        part = re.fullmatch(r'ui_icon_faction_([a-z_]+?)_01\.png', name)
        if part and part.group(1).replace('_', '').rstrip('s') == key:
            return sprite_files[name]
    return None


def index_icon_fragments(cfg, battles, portrait_file, reward_html, reward_sprite, sprites_dir, sprite_files, gameconfig_path, out_dir):
    """The HTML for the icons shown next to this page on the site's home page, one per cfg['index_icons'] entry (images
    are <img src="<folder>/<sprite>"> relative to out_dir, like the page's own). Entries:
      {"unit": "<unit id>"}                       the unit's round portrait (a quest's hero, an incursion's machine of war)
      {"reward": {"tier": t, "pos": k}}           the repeatable drop of the source battle in tier t (index), position k (1-based)
      {"reward": {"index": i}}                    ... of the source battle at list position i (-1 = the last, e.g. a final boss)
      {"sprite": "<file>.png"}                    any sprite, e.g. a faction icon ui_icon_faction_death_guard_01.png
    each with an optional "label" (hover text and a small caption). Entries with "row": 2 go on a second, smaller line:
      {"factions": "playable" | "enemy" | [faction ids]}   faction icons; "playable"/"enemy" come from the source (source_meta)
      {"units": "required" | [unit ids]}                    small round portraits; "required" = the characters an Extremis needs
      {"text": "vs."}                                       a word between icon groups
    "size" sets the icon size in px on that line (default 28). Returns one list of HTML fragments per row."""
    rows = {1: [], 2: []}
    meta = source_meta(cfg, gameconfig_path)
    for entry in cfg.get('index_icons', []):
        label = entry.get('label', '')
        row = entry.get('row', 1)
        if row == 2:
            size = entry.get('size', 28)
            if 'text' in entry:
                rows[2].append(f'<span class="vs">{html.escape(entry["text"])}</span>')
            elif 'factions' in entry:
                ids = meta[entry['factions']] if isinstance(entry['factions'], str) else entry['factions']
                for faction in ids:
                    name = faction_sprite(faction, sprite_files)
                    src = name and reward_sprite(name)
                    if src:
                        rows[2].append(f'<img class="mini" style="width:{size}px;height:{size}px" title="{html.escape(faction)}" src="{src}">')
                    else:
                        print('no faction icon for', faction)
            elif 'units' in entry:
                ids = meta['units'] if entry['units'] == 'required' else entry['units']
                for unit in ids:
                    sprite = portrait_file(unit)
                    if not sprite:
                        print('no portrait for index icon:', unit)
                        continue
                    shutil.copyfile(os.path.join(sprites_dir, sprite), os.path.join(out_dir, 'portraits', sprite))
                    rows[2].append(f'<img class="mini round" style="width:{size}px;height:{size}px" title="{html.escape(unit)}" src="portraits/{html.escape(sprite)}">')
            continue
        if 'unit' in entry:
            sprite = portrait_file(entry['unit'])
            if not sprite:
                print('no portrait for index icon:', entry['unit'])
                continue
            shutil.copyfile(os.path.join(sprites_dir, sprite), os.path.join(out_dir, 'portraits', sprite))
            body = f'<img class="round" src="portraits/{html.escape(sprite)}">'
        elif 'sprite' in entry:
            src = reward_sprite(entry['sprite'])
            if not src:
                print('index icon sprite not found:', entry['sprite'])
                continue
            body = f'<img class="plain" src="{src}">'
        else:
            spec = entry['reward']
            if 'index' in spec:
                battle = battles[spec['index']]
            else:
                battle = next((b for b in battles if b.get('_tier') == spec['tier'] and b.get('_pos') == spec['pos']), None)
            chance_of = (battle or {}).get('loot', {}).get('chanceOf')
            if not chance_of:
                print('index icon: no repeatable reward for', spec)
                continue
            body = reward_html(chance_of)
        # every icon gets the same art box and a caption line (blank if unlabelled) so a row lines up
        rows[1].append(f'<span class="ic" title="{html.escape(label)}"><span class="art">{body}</span>'
                       f'<span class="cap">{html.escape(label) or "&nbsp;"}</span></span>')
    return [rows[1], rows[2]]


def build_page(cfg, replays_dir, assets_dir, csv_path, out_dir):
    """The page's HTML, referencing the sprites it copies into out_dir/<portraits|ranks|stars|abilities|rewards>/."""
    sprites_dir = os.path.join(assets_dir, 'sprites')
    portraits = load_portraits(sprites_dir)
    sprite_files = {f.lower(): f for f in os.listdir(sprites_dir)}
    ability_ids = load_ability_ids(os.path.join(assets_dir, 'text_assets', 'GameConfig'))
    avatar_ids = load_avatar_ids(os.path.join(assets_dir, 'text_assets', 'GameConfig'))

    def portrait_file(unit):
        """The round-portrait sprite for a unit: the config's avatar for it, else the best name match."""
        for candidate in (unit, plain_unit_id(unit)):
            avatar = avatar_ids.get(candidate)
            if avatar and f'ui_image_roundportrait_{avatar}.png'.lower() in sprite_files:
                return sprite_files[f'ui_image_roundportrait_{avatar}.png'.lower()]
        return portraits.get(normalize(unit)) or portraits.get(normalize(plain_unit_id(unit)))
    os.makedirs(os.path.join(out_dir, 'abilities'), exist_ok=True)
    missing_abilities = set()

    def ability_html(ability_id, level, kind):
        """An ability's icon above its level; just the level when the icon can't be found."""
        sprite = sprite_files.get(f'ui_icon_ability2_{ability_id}.png'.lower()) if ability_id else None
        icon = ''
        if sprite:
            shutil.copyfile(os.path.join(sprites_dir, sprite), os.path.join(out_dir, 'abilities', sprite))
            icon = f'<img src="abilities/{html.escape(sprite)}" alt="{html.escape(ability_id)}" title="{html.escape(ability_id)}">'
        else:
            missing_abilities.add(ability_id)
        return f'<div class="ability">{icon}<span title="{kind} ability level">{level}</span></div>'
    os.makedirs(os.path.join(out_dir, 'portraits'), exist_ok=True)
    os.makedirs(os.path.join(out_dir, 'ranks'), exist_ok=True)
    os.makedirs(os.path.join(out_dir, 'bonuses'), exist_ok=True)
    os.makedirs(os.path.join(out_dir, 'stars'), exist_ok=True)
    for name in STAR_SPRITES.values():
        shutil.copyfile(os.path.join(sprites_dir, name), os.path.join(out_dir, 'stars', name))
    battles = load_source_battles(cfg, os.path.join(assets_dir, 'text_assets', 'GameConfig'))
    missing_rewards = set()
    os.makedirs(os.path.join(out_dir, 'rewards'), exist_ok=True)

    def reward_sprite(name):
        """Copy a sprite into rewards/ and return its relative path, or None if it isn't in the dump."""
        sprite = sprite_files.get(name.lower())
        if not sprite:
            return None
        shutil.copyfile(os.path.join(sprites_dir, sprite), os.path.join(out_dir, 'rewards', sprite))
        return f'rewards/{html.escape(sprite)}'

    def reward_html(chance_of):
        """The battle's repeatable drop (`chanceOf`: an upgrade, unit shards or mythic shards) as stacked sprites."""
        item, _, odds = chance_of.partition('%')
        tip = html.escape(f'{item} ({odds})' if odds else item)
        shard = re.match(r'(shards|mythicShards)_(\w+)$', item)
        upgrade = re.match(r'upg(?:Hp|Arm|Dmg)([CURELM])\d', item)
        if shard:
            mythic = shard.group(1) == 'mythicShards'
            portrait = portrait_file(shard.group(2))
            layers = [
                reward_sprite('ui_icon_character_shard_mythic.png' if mythic else 'ui_icon_character_shard_default.png'),
                portrait and reward_sprite(portrait),
            ]
            if all(layers):
                return f'<div class="reward shard" title="{tip}"><img src="{layers[0]}"><img class="shard-portrait" src="{layers[1]}"></div>'
        elif upgrade:
            layers = [
                reward_sprite('ui_underlay_upgrades.png'),
                reward_sprite(f'ui_icon_upgrade_{item}.png'),
                reward_sprite(f'ui_frame_upgrades_{UPGRADE_RARITIES[upgrade.group(1)]}.png'),
            ]
            if all(layers):
                return (f'<div class="reward upgrade" title="{tip}"><img class="up-bg" src="{layers[0]}">'
                        f'<img class="up-icon" src="{layers[1]}"><img class="up-frame" src="{layers[2]}"></div>')
        missing_rewards.add(item)
        return f'<div class="reward-text" title="{tip}">{html.escape(item)}</div>'

    missing_powerups = set()

    def powerup_img(powerup):
        """The power-up's icon as an <img> (title = its name), or '' when the sprite isn't in the dump."""
        kind = powerup['id'].partition('_')[0]
        stem = POWERUP_TYPES.get(kind, (None, None))[0]
        src = reward_sprite(powerup.get('sprite') or f'ui_icon_enhancement_{stem}_01.png')
        if not src:
            missing_powerups.add(powerup['id'])
            return ''
        return f'<img src="{src}" alt="" title="{html.escape(powerup_name(powerup))}">'

    def powerup_name(powerup):
        return powerup.get('name') or POWERUP_TYPES.get(powerup['id'].partition('_')[0], (None, powerup['id']))[1]

    def powerup_card(taken, alt=False):
        """A card of its own between two battles: each power-up taken, an arrow, the character it went to."""
        chips = []
        for powerup in taken:
            if not powerup.get('unit'):   # a party-wide power-up (a summon, a resurrect): no character to point at
                chips.append(f'<span class="pk" title="{html.escape(powerup_name(powerup))}">{powerup_img(powerup)}{html.escape(powerup_name(powerup))}</span>')
                continue
            sprite = portrait_file(powerup['unit'])
            portrait = reward_sprite(sprite) if sprite else None
            who = (f'<img class="pk-unit" src="{html.escape(portrait)}" alt="" title="{html.escape(short_name(powerup["unit"]))}">'
                   if portrait else '')
            chips.append(f'<span class="pk" title="{html.escape(powerup_name(powerup))} to {html.escape(short_name(powerup["unit"]))}">'
                         f'{powerup_img(powerup)}{html.escape(powerup_name(powerup))}<span class="pk-arrow">\u2192</span>{who}'
                         f'{html.escape(short_name(powerup["unit"]))}</span>')
        return f'<div class="card powerups"><h3>Power-ups taken</h3>{token_badge if alt else ""}<div class="pk-list">{"".join(chips)}</div></div>'

    def unit_html(unit, rank, star_level, active_level, passive_level, rarity, held=()):
        """One unit: stars, rarity-haloed portrait, rank icon, then its two ability icons and levels. `held`: the
        power-ups it carries, stacked down the portrait's right edge from the top."""
        sprite = portrait_file(unit)
        if not sprite:
            missing.add(unit)
            portrait = f'<span class="missing" title="{html.escape(unit)}">{html.escape(unit)}</span>'
        else:
            shutil.copyfile(os.path.join(sprites_dir, sprite), os.path.join(out_dir, 'portraits', sprite))
            portrait = f'<img class="{HALO_CLASSES.get(rarity, "")}" src="portraits/{html.escape(sprite)}" alt="{html.escape(unit)}" title="{html.escape(unit)}">'
        rank_html = ''
        if rank is not None:
            rsprite = rank_sprite(rank)
            if os.path.exists(os.path.join(sprites_dir, rsprite)):
                shutil.copyfile(os.path.join(sprites_dir, rsprite), os.path.join(out_dir, 'ranks', rsprite))
                rank_html = f'<img class="rank" src="ranks/{rsprite}" alt="rank {rank}" title="rank {rank}">'
            else:
                missing_ranks.add(rank)
                rank_html = f'<span class="missing">rank {rank}</span>'
        stars_html = ''
        if star_level is not None:
            slots = ''.join(
                (f'<img class="wings" src="stars/{STAR_SPRITES[colour]}">' if colour == 'wings' else f'<img src="stars/{STAR_SPRITES[colour]}">') * count for colour, count in star_icons(star_level)
            )
            stars_html = f'<div class="stars" title="star level {star_level}">{slots}</div>'
        # Active ability on the left, passive on the right (the tertiary level is 0 for every unit here).
        abilities_html = ''
        if active_level is not None and passive_level is not None:
            active_id, passive_id = ability_ids.get(unit) or ability_ids.get(plain_unit_id(unit), (None, None))
            abilities_html = (
                f'<div class="abilities">{ability_html(active_id, active_level, "active")}'
                f'{ability_html(passive_id, passive_level, "passive")}</div>'
            )
        pups_html = f'<div class="pups">{"".join(powerup_img(p) for p in held)}</div>' if held else ''
        return f'<div class="unit">{stars_html}<div class="pic">{portrait}{rank_html}{pups_html}</div>{abilities_html}</div>'

    tiers = tier_defs(cfg, battles)
    cards, alt_cards, missing, missing_ranks = [], [], set(), set()
    roster_seen = {}   # unit id -> [[rank, stars, active, passive, rarity], ...] over the replays shown
    boost = cfg.get('roster_boost') or {}
    lightning_warnings = []
    # The quest's featured character (the first `unit` icon in index_icons, or `featured_unit`) is not judged by the hits bonuses.
    featured = cfg.get('featured_unit') or next((i['unit'] for i in cfg.get('index_icons', []) if i.get('unit')), None)
    boost_seen = {}    # same, over the replays named in cfg['roster_boost']['replays'] (kept out of roster_seen)
    low_label = ''
    top = cfg.get('roster_top') or {}   # {"replays": [...], "text": "..."}: those replays' characters get a box above the main roster
    top_seen = {}
    with open(csv_path, newline='') as f:
        rows = list(csv.DictReader(f))
    replays = [load_replay(os.path.join(replays_dir, row['filename'])) for row in rows]
    # Several replays of one battle: keep only the most recently recorded - except replays named in cfg["variant_labels"]
    # ({"<csv filename>": "label"}), which are different takes on the same battle and are all kept.
    variants = cfg.get('variant_labels', {})
    latest = {}
    # cfg["distractions"] = {"label": "Havoc Distractions"}: replays that were not won are not collapsed into "latest per title".
    # Every lost attempt at a battle (identical recordings counted once) goes into one card for that battle, ahead of the card for
    # the win; the lost attempts' characters stay out of the roster.
    distract_cfg = cfg.get('distractions') or {}
    failed = {}          # title -> [replay indexes], oldest first
    failed_content = set()
    # cfg["replay_groups"] = {"<csv filename>": {"replays": [more csv filenames], "note": "..."}}: one card for that replay's battle with a link
    # to each take ("Replay 1" is the named one) and the note under them; "lightning_icons": true marks each button with a bolt. The extra takes get the same win / turn / bonus checks.
    groups = cfg.get('replay_groups') or {}
    grouped = {name for g in groups.values() for name in g.get('replays', [])}
    for i, (row, data) in enumerate(zip(rows, replays)):
        if row['filename'] in grouped:
            continue
        if distract_cfg and data.get('BattleResult', {}).get('EndReason') != 'PlayerWon':
            content = hashlib.sha256(json.dumps(data['Messages'], sort_keys=True).encode()).hexdigest()
            if content not in failed_content:
                failed_content.add(content)
                failed.setdefault(row['title'], []).append(i)
            continue
        key = (row['title'], row['filename']) if row['filename'] in variants else (row['title'], None)
        if key not in latest or recorded_at(data) > recorded_at(replays[latest[key]]):
            latest[key] = i
    skipped = len(rows) - len(latest) - sum(len(v) for v in failed.values()) - sum(1 for r in rows if r['filename'] in grouped)
    terms = load_terms(cfg.get('i2_path'))
    map_files = {}
    if battles and cfg.get('maps', True):
        wanted = set()
        for i in latest.values():
            battle = battles[source_index(cfg, rows[i]['title'])]
            if battle.get('BoardId') or battle.get('boardId'):
                wanted.add((battle.get('BoardId') or battle.get('boardId'), battle.get('SpawnPointsSet', 0)))
        map_files = render_maps(assets_dir, out_dir, wanted, cfg.get('map_scale', 0.4))
    unit_facts = load_unit_facts(os.path.join(assets_dir, 'text_assets', 'GameConfig'))
    short_name = lambda unit: terms.get(f'Units/{unit}_ExtraShortName') or terms.get(f'Units/{unit}_ShortName') or unit
    # cfg["powerups"] (incursions): [{"id": "HitBoost_01", "unit": "<unit id>", "node": N, "name"?, "sprite"?}, ...] - the
    # enhancement taken at node N of the run (a replay title's number, see "powerup_node_regex") and the character it went to.
    powerups = cfg.get('powerups') or []
    node_regex = cfg.get('powerup_node_regex', r'(\d+)\s*$')
    powerup_node = lambda title: int(re.search(node_regex, title).group(1))
    # cfg["alt_token"] = {"replays": [csv filenames], "label"?, "heading"?, "note": "...", "sprite"?}: battles played on a separate token (a
    # second run through the incursion). They come after all the others, badged, in a section of their own headed "heading" with the note; only the
    # powerups marked {"token": "alt"} apply to them, and the others apply to the remaining battles.
    alt_cfg = cfg.get('alt_token') or {}
    alt_replays = set(alt_cfg.get('replays', []))
    token_label = alt_cfg.get('label', 'Second token')
    token_icon = reward_sprite(alt_cfg.get('sprite', 'ui_icon_battle_token_mow.png')) if alt_cfg else None
    token_img = f'<img src="{token_icon}" alt="">' if token_icon else ''
    token_badge = (f'<span class="token-badge" title="{html.escape(alt_cfg.get("note", token_label))}">{token_img}{html.escape(token_label)}</span>'
                   if alt_cfg and alt_cfg.get('badges', True) else '')
    token_note = (f'<div class="token-note">{token_img}<span>{html.escape(alt_cfg["note"])}</span></div>'
                  if alt_cfg.get('note') else '')
    token_heading = alt_cfg.get('heading', token_label)
    shown_nodes = [(powerup_node(rows[i]['title']), rows[i]['filename'] in alt_replays) for i in latest.values()] if powerups else []
    for i in sorted(latest.values()):
        row = rows[i]
        replay_units = player_units(replays[i])
        for unit, *stats in replay_units:
            if row['filename'] in top.get('replays', []):
                top_seen.setdefault(unit, []).append(stats)
            else:
                (boost_seen if row['filename'] in boost.get('replays', []) else roster_seen).setdefault(unit, []).append(stats)
        # Power-ups: one taken at node N is held for every later battle, and shown as "taken" on the first one after N.
        alt = row['filename'] in alt_replays
        node = powerup_node(row['title']) if powerups else None
        # alt_token "continues": true = the second token picked the run up where the first stopped, so every power-up taken so far is held.
        continues = bool(alt_cfg.get('continues'))
        mine = powerups if continues else [p for p in powerups if (p.get('token') == 'alt') == alt]
        held = [p for p in mine if p['node'] < node] if powerups else []
        previous = max((n for n, a in shown_nodes if (continues or a == alt) and n < node), default=-1) if powerups else -1
        taken = [p for p in held if p['node'] > previous]
        imgs = [unit_html(unit, *stats, held=[p for p in held if p.get('unit') == unit]) for unit, *stats in replay_units]
        number = battle_number(cfg, battles, row['title'])
        source_battle = battles[source_index(cfg, row['title'])] if battles else None
        tier = tier_of(cfg, tiers, number, source_battle)
        chance_of = battles and battles[source_index(cfg, row['title'])].get('loot', {}).get('chanceOf')
        reward = reward_html(chance_of) if chance_of else ''
        # Bonus/challenge battles (campaign ids like 03B) show as "<title> Challenge 3B" and sort just after battle 3.
        suffix = ''
        if source_battle and battles:
            for key in cfg.get('number_keys', ['battleNr', 'battleId']):
                found = re.match(r'\d+([A-Za-z]+)$', str(source_battle.get(key, '')))
                if found:
                    suffix = found.group(1).upper()
                    break
        label = cfg.get('label', '{title} Battle {n}').format(
            title=cfg['title'], n=f'{number}{suffix}', tier=(tier[1].get('name') or '') if tier else '', k=(source_battle or {}).get('_pos', number))
        if suffix:
            label = f"{cfg['title']} Challenge {number}{suffix}"
        if row['filename'] in variants:
            label += f' ({variants[row["filename"]]})'
        # A battle's `lightningVictory` is the most player turns a lightning victory allows (quests have it; assumed to count
        # the player's own turns). Anything slower, or not a win, is reported at the end of the build.
        result = replays[i].get('BattleResult', {}).get('EndReason')
        if result != 'PlayerWon':
            lightning_warnings.append(f'{row["filename"]}: {label} did not end in a win ({result})')
        elif source_battle and source_battle.get('lightningVictory'):
            turns = player_turns(replays[i])
            if turns > int(source_battle['lightningVictory']):
                lightning_warnings.append(f'{row["filename"]}: {label} took {turns} turns, lightning victory needs '
                                          f'{source_battle["lightningVictory"]} or fewer')
        group = groups.get(row['filename'])
        group_rows = [(row, replays[i])] + [(r, replays[j]) for name in (group or {}).get('replays', []) for j, r in enumerate(rows) if r['filename'] == name]
        for extra_row, extra_data in group_rows[1:]:
            extra_result = extra_data.get('BattleResult', {}).get('EndReason')
            if extra_result != 'PlayerWon':
                lightning_warnings.append(f'{extra_row["filename"]}: {label} did not end in a win ({extra_result})')
            elif source_battle and source_battle.get('lightningVictory') and player_turns(extra_data) > int(source_battle['lightningVictory']):
                lightning_warnings.append(f'{extra_row["filename"]}: {label} took {player_turns(extra_data)} turns, lightning victory needs '
                                          f'{source_battle["lightningVictory"]} or fewer')
            extra_lineup = [unit for unit, *_ in player_units(extra_data)]
            for objective in (source_battle or {}).get('Objectives', []):
                status, violators = check_objective(objective, extra_lineup, unit_facts, featured)
                if status == 'unmet' and extra_row['filename'] not in cfg.get('bonuses_confirmed', []):
                    lightning_warnings.append(f'{extra_row["filename"]}: {label} bonus NOT MET ({objective_text(terms, objective)[0]}): {", ".join(violators)}')
        replay_links = ''
        team_html = f'<div class="team">{"".join(imgs)}</div>'
        if group:
            # Takes with a different line-up (as a set of units) than the first get their own team row, each followed by its own replay buttons.
            lineups = {}   # frozenset of unit ids -> [team html, [replay numbers]]
            for n, (r, data_) in enumerate(group_rows, 1):
                members = player_units(data_)
                entry = lineups.setdefault(frozenset(u for u, *_ in members), [f'<div class="team">{"".join(unit_html(u, *st) for u, *st in members)}</div>', []])
                entry[1].append((n, r))
            limit = int((source_battle or {}).get('lightningVictory') or 0) if group.get('lightning_icons') else 0
            takes = {r['filename']: data_ for r, data_ in group_rows}

            def pill(n, r):
                icon = ''
                if limit:
                    data_ = takes[r['filename']]
                    won = data_.get('BattleResult', {}).get('EndReason') == 'PlayerWon'
                    icon = bolt_icon(won and player_turns(data_) <= limit)
                return f'<a class="replay-pill" href="{html.escape(r["url"] or "#")}">Replay {n}{icon}</a>'
            note_html = f'<p class="replay-note">{html.escape(group["note"])}</p>' if group.get('note') else ''
            if len(lineups) == 1:
                replay_links = (f'<div class="replay-links"><span class="replay-links-n">{len(group_rows)} replays</span>'
                                + ''.join(pill(n, r) for n, r in next(iter(lineups.values()))[1]) + '</div>' + note_html)
            else:
                team_html = ''.join(f'{t}<div class="replay-links">' + ''.join(pill(n, r) for n, r in rs) + '</div>' for t, rs in lineups.values())
                replay_links = note_html
        bonuses, warning = '', ''
        if source_battle and source_battle.get('Objectives'):
            items, unmet = [], []
            lineup = [unit for unit, *_ in replay_units]
            for objective in source_battle['Objectives']:
                name, description = objective_text(terms, objective)
                status, violators = check_objective(objective, lineup, unit_facts, featured)
                if status == 'unmet' and row['filename'] in cfg.get('bonuses_confirmed', []):
                    status, violators = 'met', []   # the user saw the game award it: the static unit-facts check is stricter than the game
                sprite, restriction = objective_icon(sprite_files, objective)
                if sprite:
                    shutil.copyfile(os.path.join(sprites_dir, sprite), os.path.join(out_dir, 'bonuses', sprite))
                    icon = f'<span class="restrict{" no" if restriction else ""}"><img src="bonuses/{html.escape(sprite)}" alt=""></span>'
                else:
                    icon = '<span class="restrict blank"></span>'
                who = ', '.join(short_name(u) for u in violators)
                if status == 'unmet':
                    unmet.append((name, who))
                    description += f' - NOT MET in this replay: {who}'
                elif status == 'assumed':
                    description += ' (not checked: it depends on what happens in the battle)'
                items.append(f'<li class="{status}" title="{html.escape(description)}">{icon}<b>+{objective.get("Score")}</b> '
                             f'<span class="req">{html.escape(name)}</span>'
                             + (f' <span class="why">{html.escape(who)}</span>' if status == 'unmet' else '') + '</li>')
            if terms:
                bonuses = f'<ul class="bonuses" title="Bonus requirements">{"".join(items)}</ul>'
            if unmet:
                tip = '; '.join(f'{name}: {who}' for name, who in unmet)
                warning = (f'<span class="warn" title="{html.escape(tip)}">\u26a0 '
                           f'{len(unmet)} bonus{"es" if len(unmet) > 1 else ""} not met</span>')
        if row['filename'] in cfg.get('not_lightning', []):
            # Flagged by the user in the config (what the replay's own turn count shows is reported separately above).
            warning += '<span class="warn" title="Not a lightning victory">\u26a0 Not a lightning victory</span>'
        map_toggle = map_thumb = map_overlay = ''
        if source_battle:
            board = source_battle.get('BoardId') or source_battle.get('boardId')
            found = map_files.get((board, source_battle.get('SpawnPointsSet', 0)))
            if found:
                path_, ratio = found
                toggle = f'map-{i}'
                picture = f'src="{path_}" alt="Map {html.escape(board)}" style="--ar:{ratio}"'
                map_toggle = f'<input type="checkbox" id="{toggle}" class="map-open" aria-label="Show the map of {html.escape(board)}">'
                map_thumb = f'<label class="map-thumb" for="{toggle}" title="Show the map"><img class="map" {picture}></label>'
                map_overlay = (f'<label class="lb" for="{toggle}"><img class="map-full" {picture}>'
                               f'<span class="lb-cap">{html.escape(board)} \u00b7 blue: where you deploy \u00b7 yellow: enemy spawns \u00b7 click to close</span></label>')
        # The title link is stretched over the whole card (see .card-title::after) so the card is clickable, while the map
        # thumbnail sits above it as its own control - a link can't contain another interactive element.
        (alt_cards if alt else cards).append((number + (.25 if suffix else 0), tier and tier[0], f'<div class="card{" multi" if group else ""}{" tiered tier-%d" % tier[0] if tier else ""}">{map_toggle}'
            f'<div class="card-head"><div class="head-left">{map_thumb}<a class="card-title" href="{html.escape(row["url"] or "#")}">{html.escape(label)}</a>{token_badge if alt else ""}</div>{warning}{reward}</div>'
            f'<div class="body">{team_html}{replay_links}{bonuses}</div>{map_overlay}</div>'
        ))
        # The power-ups taken since the previous battle of the same run get a card of their own, just before this one.
        if taken:
            (alt_cards if alt else cards).append((number - .5, tier and tier[0], powerup_card(taken, alt)))
    # One card per battle that was lost: every attempt's team, each linking to its own replay, just ahead of the battle's win.
    for title, indexes in failed.items():
        indexes.sort(key=lambda j: recorded_at(replays[j]))
        alt = rows[indexes[0]]['filename'] in alt_replays
        number = battle_number(cfg, battles, title)
        source_battle = battles[source_index(cfg, title)] if battles else None
        tier = tier_of(cfg, tiers, number, source_battle)
        label = cfg.get('label', '{title} Battle {n}').format(
            title=cfg['title'], n=number, tier=(tier[1].get('name') or '') if tier else '', k=(source_battle or {}).get('_pos', number))
        attempts = ''.join(
            f'<a class="attempt" href="{html.escape(rows[j]["url"] or "#")}"><span class="attempt-n">Attempt {k}</span>'
            f'<div class="team">{"".join(unit_html(unit, *stats) for unit, *stats in player_units(replays[j]))}</div></a>'
            for k, j in enumerate(indexes, 1))
        count = f'{len(indexes)} failed attempt{"s" if len(indexes) > 1 else ""}'
        (alt_cards if alt else cards).append((number - .25, tier and tier[0],
            f'<div class="card distractions{" tiered tier-%d" % tier[0] if tier else ""}">'
            f'<div class="card-head"><div class="head-left"><span class="card-title">{html.escape(distract_cfg.get("label", "Failed attempts"))}'
            f'</span><span class="distract-for">{html.escape(label)}</span>{token_badge if alt else ""}</div>'
            f'<span class="warn" title="None of these attempts won the battle">✖ {count}</span></div>'
            f'<div class="attempts">{attempts}</div></div>'))
    # The best each unit reached in any replay shown, in the order the units first appear.
    # With cfg["roster_boost"] = {"replays": [...], "label": "Super juiced"}: the roster shows each unit's normal best, and
    # for units that are better in the boosted replays, an arrow to that boosted version. Units that only appear boosted
    # are shown boosted (there is no normal version to point from); units whose stats don't differ get no arrow.
    boost_label = boost.get('label', 'Boosted')
    # cfg["roster_extra"] = {"units": [...], "label": "..."}: those units leave the main roster for a box of their own with the
    # label as its legend. cfg["roster_boost"]["arrows"] = false: no lower version or arrow; every unit shows its best across
    # all replays, the boost replays included.
    extra = cfg.get('roster_extra') or {}
    extra_units = set(extra.get('units', []))
    arrows = boost.get('arrows', True)
    slots = 0
    parts = []
    extra_parts = []
    def add(unit, html_, weight):
        nonlocal slots
        if unit in extra_units:
            extra_parts.append(html_)
        else:
            parts.append(html_)
            slots += weight
    for unit, records in roster_seen.items():
        normal = best_of(records)
        boosted = best_of(boost_seen[unit]) if unit in boost_seen else None
        if boosted and not arrows:
            add(unit, unit_html(unit, *best_of(records + boost_seen[unit])), 1)
        elif boosted and boosted != normal:
            add(unit, f'<div class="pair">{unit_html(unit, *normal)}<span class="arrow" title="{html.escape(boost_label)} version">\u2192</span>'
                      f'<div class="boosted" title="{html.escape(boost_label)} version">{unit_html(unit, *boosted)}</div></div>', 2.4)
        else:
            add(unit, unit_html(unit, *normal), 1)
    for unit, records in boost_seen.items():
        if unit not in roster_seen:
            add(unit, unit_html(unit, *best_of(records)) if not arrows else
                f'<div class="boosted" title="{html.escape(boost_label)} version only">{unit_html(unit, *best_of(records))}</div>', 1)
    roster_html = ''.join(parts)
    # Wrap a long roster into evenly filled rows (12 units -> 6 + 6, not 11 + 1): each unit column is ~90px with its gap.
    rows_needed = max(1, -(-int(slots + .5) // 8))
    # (one unit of slack: arrow pairs are atomic and wouldn't pack into a width of exactly slots / rows)
    roster_style = f' style="max-width:{(-(-int(slots + .5) // rows_needed) + 1) * 90}px"' if rows_needed > 1 else ''
    roster_note = ''
    if boost_seen and arrows:
        roster_note = f'<p class="roster-note">\u2192 points to the {html.escape(boost_label.lower())} version of a character</p>'
    top_section = (f'<section class="roster top"><div class="team">{"".join(unit_html(u, *best_of(r)) for u, r in top_seen.items())}</div>'
                   + (f'<p class="intro">{html.escape(top["text"])}</p>' if top.get('text') else '') + '</section>') if top_seen else ''
    if top.get('split') and top_seen:
        # "split": the top box shows every character at the best levels over all replays (the full-marks run); the box below it,
        # headed by top["low_label"], shows only the characters whose levels in the other replays are lower, at those levels.
        everyone = {}
        for unit, records in list(roster_seen.items()) + list(top_seen.items()):
            everyone.setdefault(unit, []).extend(records)
        top_section = (f'<section class="roster top"><div class="team">{"".join(unit_html(u, *best_of(r)) for u, r in everyone.items())}</div>'
                       + (f'<p class="intro">{html.escape(top["text"])}</p>' if top.get('text') else '') + '</section>')
        lower = [(u, best_of(r)) for u, r in roster_seen.items() if best_of(r) != best_of(everyone[u])]
        roster_html = ''.join(unit_html(u, *stats) for u, stats in lower)
        rows_needed, roster_style = 1, ''
        low_label = f'<p class="low-label">{html.escape(top.get("low_label", ""))}</p>' if top.get('low_label') else ''
        if not lower:
            low_label = ''
    extra_section = (f'<section class="roster extra"><div class="team">{"".join(extra_parts)}</div>'
                     f'<p class="roster-note">{html.escape(extra.get("label", ""))}</p></section>') if extra_parts else ''
    high_first = descending(cfg)
    layout = cfg.get('layout', 'rows' if high_first else 'grid')   # quests list one battle per row, like the in-game quest screen
    if tiers:
        tier_sections = ''.join(
            f'<section class="tier tier-{i}"><h2>{html.escape(tier["label"])}</h2><div class="grid">'
            + ''.join(card for number, index, card in sorted(cards, key=lambda c: c[0], reverse=high_first) if index == i)
            + '</div></section>'
            for i, tier in (reversed(list(enumerate(tiers))) if high_first else enumerate(tiers))
            if any(index == i for _, index, _ in cards)
        )
    else:
        tier_sections = '<section class="tier"><div class="grid">' + ''.join(c for _, _, c in sorted(cards, key=lambda c: c[0])) + '</div></section>'
    if alt_cards:
        tier_sections += (f'<section class="tier cleanup"><h2 class="cleanup-title">{token_img}{html.escape(token_heading)}</h2>{token_note}<div class="grid">'
                          + ''.join(c for _, _, c in sorted(alt_cards, key=lambda c: c[0], reverse=high_first)) + '</div></section>')
    # The halo around a portrait is its rarity's colour - the same palette as the quest tiers (Common brown ... Mythic orange).
    halo_css = ''.join(f'.halo-{i}{{border-radius:50%;box-shadow:0 0 8px 3px {color}}}' for i, (_, color) in enumerate(QUEST_TIERS))
    tier_css = ''.join(f'.tier-{i}{{--tier:{tier["color"]}}}' for i, tier in enumerate(tiers))
    byline = f' <span class="by">by {html.escape(cfg["author"])}</span>' if cfg.get('author') else ''
    page_title = html.escape(cfg['title'] + (f' by {cfg["author"]}' if cfg.get('author') else ''))
    promo = (f'<div class="promo"><span class="promo-label">{html.escape(cfg.get("promo_label", "Promo code"))}</span>'
             f'<span class="promo-code" title="Click to select, then copy">{html.escape(cfg["promo_code"])}</span>'
             + (f'<span class="promo-note">{html.escape(cfg["promo_note"])}</span>' if cfg.get('promo_note') else '') + '</div>') if cfg.get('promo_code') else ''
    intro = f'<p class="intro">{html.escape(cfg["intro"])}</p>' if cfg.get('intro') else ''
    # cfg["notice"]: a line under the character summary, {"icon"?: sprite, "before"?, "highlight"?, "color"?, "after"?}; the highlighted
    # words are underlined and coloured, and the sprite (from the dump) comes before the text.
    notice = ''
    if cfg.get('notice'):
        n = cfg['notice']
        icon_src = reward_sprite(n['icon']) if n.get('icon') else None
        if n.get('icon') and not icon_src:
            print('no sprite for notice icon:', n['icon'])
        icon = f'<img src="{icon_src}" alt="">' if icon_src else ''
        mark = (f'<span class="hl" style="color:{html.escape(n.get("color", "#ffc107"))}">{icon}{html.escape(n["highlight"])}</span>'
                if n.get('highlight') else icon)
        notice = f'<p class="notice">{html.escape(n.get("before", ""))}{mark}{html.escape(n.get("after", ""))}</p>'
    # cfg["banner"]: {"text", "code"?, "until"}: a bar across the top that vanishes (checked in the visitor's browser) once the
    # UTC time in "until" (e.g. "2026-11-16T00:00:00Z") has passed. It reads "<text><code>. Live Until <until>".
    banner = ''
    if cfg.get('banner'):
        b = cfg['banner']
        when = datetime.datetime.strptime(b['until'], '%Y-%m-%dT%H:%M:%SZ')
        pills = ''
        for r in b.get('rewards', []):   # [{"sprite": "stamina.png" | "portrait": "<unit id>" (shown on a shard), "label": "25 energy"}]
            if r.get('portrait'):
                frame, face = reward_sprite('ui_icon_character_shard_default.png'), portrait_file(r['portrait'])
                face = face and reward_sprite(face)
                icon = f'<span class="sh"><img src="{frame}" alt=""><img class="sp" src="{face}" alt=""></span>' if frame and face else ''
            else:
                src = reward_sprite(r['sprite'])
                icon = f'<img src="{src}" alt="">' if src else ''
            if not icon:
                print('no sprite for banner reward:', r)
            pills += f'<span class="rw">{html.escape(r["label"])}{icon}</span>'
        pills = f'<span class="pill">{pills}</span>' if pills else ''
        banner = (f'<div class="banner" hidden data-until="{b["until"]}" data-from="{b.get("from", "")}" data-code="{html.escape(b.get("code", ""))}" title="Click to copy the code">{html.escape(b["text"])}<b>{html.escape(b.get("code", ""))}</b>. '
                  + (html.escape(b['until_label']) if b.get('until_label') else f'Live Until <span class="until">{when:%B} {when.day}, {when.year} {when:%H:%M:%S} UTC</span>')
                  + f' <span class="copied" hidden>(copied!)</span>{pills}</div>'
                  '<script>document.querySelectorAll(".banner").forEach(function(b){if(Date.now()>=Date.parse(b.dataset.until)||(b.dataset.from&&Date.now()<Date.parse(b.dataset.from))){b.remove();return}b.hidden=false;var u=b.querySelector(".until");try{u.textContent=new Date(b.dataset.until).toLocaleString(undefined,{dateStyle:"long",timeStyle:"long"})}catch(e){}b.addEventListener("click",function(){var c=b.dataset.code,m=b.querySelector(".copied");function ok(){m.hidden=false;setTimeout(function(){m.hidden=true},1500)}function fb(){var t=document.createElement("textarea");t.value=c;document.body.appendChild(t);t.select();try{if(document.execCommand("copy"))ok()}catch(e){}t.remove()}if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(c).then(ok,fb)}else fb()})})</script>')
    # cfg["lead"]: a paragraph under the title, above everything else; "[words](https://...)" in it becomes a link.
    lead = ''
    if cfg.get('lead'):
        linked = re.sub(r'\[([^\]]+)\]\((https://[^)\s]+)\)', r'<a href="\2" target="_blank" rel="noopener">\1</a>', html.escape(cfg['lead']))
        lead = f'<p class="lead">{linked}</p>'
    page = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{page_title}</title>'
        '<link rel="preconnect" href="https://fonts.googleapis.com">'
        '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Chakra+Petch:wght@400;500;600;700&display=swap">'
        f'<style>{PAGE_CSS}{NOTICE_CSS}{BANNER_CSS}{tier_css}{halo_css}</style></head><body><main{" class=rows" if layout == "rows" else ""}>'
        f'{banner}<header><h1>{html.escape(cfg["title"])}{byline}</h1>{lead}</header>'
        f'{top_section}'
        f'<section class="roster">{promo}{low_label}<div class="team"{roster_style}>{roster_html}</div>{roster_note}{notice}{intro}</section>'
        f'{extra_section}'
        f'{tier_sections}</main></body></html>'
    )
    cfg['_index_icons'] = index_icon_fragments(cfg, battles, portrait_file, reward_html, reward_sprite, sprites_dir, sprite_files,
                                           os.path.join(assets_dir, 'text_assets', 'GameConfig'), out_dir)
    battle_count = (sum(1 for _, _, card in cards + alt_cards if not card.startswith(('<div class="card powerups"', '<div class="card distractions')))
                    + sum(len(v) for v in failed.values()))
    cfg['_roster'] = roster_html
    cfg['_banner'] = banner
    cfg['_meta'] = {'replays': battle_count, 'recorded': max((recorded_at(replays[i]) for i in latest.values()), default=0)}
    print(f'{battle_count} replays ({skipped} earlier attempts at the same battle left out)')
    if failed:
        print(f'{sum(len(v) for v in failed.values())} lost attempts grouped into {len(failed)} "{distract_cfg.get("label", "Failed attempts")}" cards')
    for warning_text in lightning_warnings:
        print('WARNING not a lightning victory:', warning_text)
    if any(not row['url'] for row in rows):
        print('some replays have no URL yet: their cards link to "#" until the replays are uploaded and the CSV is filled in')
    if missing:
        print('no portrait for:', ', '.join(sorted(missing)))
    if missing_rewards:
        print('no reward icon for:', sorted(missing_rewards))
    if missing_powerups:
        print('no power-up icon for:', sorted(missing_powerups))
    if missing_abilities:
        print('no ability icon for:', sorted(a for a in missing_abilities if a))
    if missing_ranks:
        print('no rank icon for ranks:', sorted(missing_ranks))
    return page


# Longest side (px) to shrink each sprite folder's images to: about twice the size they're drawn at.
IMAGE_MAX_PX = {'portraits': 192, 'ranks': 128, 'stars': 128, 'abilities': 96, 'rewards': 192, 'bonuses': 96, 'maps': 700}
MAP_WEBP_QUALITY = 72   # battle maps are photographic textures: WebP is ~8x smaller than PNG and the hex overlay survives it
FONT_CSS_URL = 'https://fonts.googleapis.com/css2?family=Chakra+Petch:wght@400;500;600;700&display=swap'
FONT_LINK_TAGS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    f'<link rel="stylesheet" href="{FONT_CSS_URL}">'
)


def image_bytes(path, folder):
    """(bytes, mime type) of an image ready to embed: shrunk to about twice its display size when Pillow is there,
    and battle maps re-encoded as WebP."""
    data = open(path, 'rb').read()
    if Image is None:
        return data, 'image/png'
    img = Image.open(io.BytesIO(data))
    img.thumbnail((IMAGE_MAX_PX[folder],) * 2, Image.LANCZOS)  # only ever shrinks
    out = io.BytesIO()
    if folder == 'maps':
        img.convert('RGB').save(out, 'WEBP', quality=MAP_WEBP_QUALITY, method=6)
        return out.getvalue(), 'image/webp'
    img.save(out, 'PNG', optimize=True)
    return out.getvalue(), 'image/png'


def embedded_font_css(site_dir=None):
    """@font-face rules for the latin subset of Chakra Petch, or None on any failure. With site_dir the font files are
    written to <site_dir>/assets/fonts/ and the rules to <site_dir>/assets/fonts.css (returned as that file's text);
    otherwise the font files are inlined into the rules."""
    try:
        # A browser user agent makes Google serve woff2 files.
        fetch = lambda url: urllib.request.urlopen(urllib.request.Request(
            url, headers={'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0'}), timeout=30).read()
        css = fetch(FONT_CSS_URL).decode()
        faces = []
        for block in re.findall(r'/\* latin \*/\s*@font-face\s*\{(.*?)\}', css, re.S):
            url = re.search(r'url\((https://[^)]+)\)', block).group(1)
            raw = fetch(url)
            if site_dir:
                name = hashlib.sha1(raw).hexdigest()[:16] + '.woff2'
                os.makedirs(os.path.join(site_dir, 'assets', 'fonts'), exist_ok=True)
                with open(os.path.join(site_dir, 'assets', 'fonts', name), 'wb') as f:
                    f.write(raw)
                source = f'fonts/{name}'   # relative to assets/fonts.css
            else:
                source = f'data:font/woff2;base64,{base64.b64encode(raw).decode()}'
            faces.append('@font-face{' + block.replace(url, source).strip() + '}')
        css_text = ''.join(faces) or None
        if css_text and site_dir:
            with open(os.path.join(site_dir, 'assets', 'fonts.css'), 'w') as f:
                f.write(css_text)
        return css_text
    except Exception as e:
        print('could not embed the font, linking Google Fonts instead:', e)
        return None


def store_site_image(site_dir, data, mime):
    """Write image bytes to <site_dir>/assets/img/<content hash>.<png|webp> and return that file name."""
    name = f'{hashlib.sha1(data).hexdigest()[:16]}.{"webp" if mime == "image/webp" else "png"}'
    os.makedirs(os.path.join(site_dir, 'assets', 'img'), exist_ok=True)
    with open(os.path.join(site_dir, 'assets', 'img', name), 'wb') as f:
        f.write(data)
    return name


def make_self_contained(page, work_dir, site_dir=None):
    """Swap every <img> for an <i> drawn with a CSS background and put each distinct image in the stylesheet once
    as a data URI (the same portraits and icons repeat on every card), then inline the font.
    With site_dir the images and the font go to <site_dir>/assets/ instead, named by content hash, so every page in the
    site shares them (a portrait used by three pages is stored once); the page then needs those files next to it."""
    classes, rules = {}, []   # sha1 of image bytes -> css class

    def swap(match):
        attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group(1)))
        src = html.unescape(attrs['src'])
        data, mime = image_bytes(os.path.join(work_dir, src), src.split('/')[0])
        key = hashlib.sha1(data).hexdigest()
        if key not in classes:
            classes[key] = f'img-{len(classes)}'
            if site_dir:
                name = store_site_image(site_dir, data, mime)
                rules.append(f'.{classes[key]}{{background-image:url(assets/img/{name})}}')
            else:
                rules.append(f'.{classes[key]}{{background-image:url(data:{mime};base64,{base64.b64encode(data).decode()})}}')
        out = f'<i class="{(attrs.get("class") + " " if attrs.get("class") else "")}{classes[key]}" role="img"'
        if 'alt' in attrs:
            out += f' aria-label="{attrs["alt"]}"'
        if 'title' in attrs:
            out += f' title="{attrs["title"]}"'
        if 'style' in attrs:   # e.g. a map's aspect ratio
            out += f' style="{attrs["style"]}"'
        return out + '></i>'

    page = re.sub(r'<img\b([^>]*)>', swap, page)
    font_css = embedded_font_css(site_dir)
    if font_css:
        page = page.replace(FONT_LINK_TAGS, '<link rel="stylesheet" href="assets/fonts.css">' if site_dir else '')
    return page.replace('</style>', ''.join(rules) + ('' if site_dir else font_css or '') + '</style>', 1)


INDEX_CATEGORIES = [('-quest', 'Quests'), ('-extremis', 'Extremis')]   # page-name suffix -> heading, in display order


def page_category(entry):
    """The heading a page is listed under: its config's "category", else from the page name's suffix (-quest, -extremis)."""
    if entry.get('category'):
        return entry['category']
    for suffix, heading in INDEX_CATEGORIES:
        if entry['page'].endswith(suffix + '.html'):
            return heading
    return 'Other'


def update_site_index(site_dir, cfg):
    """Record this page in <site_dir>/pages.json (title, author, replay count, when its newest replay was recorded) and
    rewrite <site_dir>/index.html from every page recorded there."""
    path = os.path.join(site_dir, 'pages.json')
    pages = json.load(open(path)) if os.path.exists(path) else {}
    meta = cfg.get('_meta', {})
    pages[cfg['page']] = {'page': cfg['page'], 'title': cfg['title'], 'author': cfg.get('author', ''),
                          'category': cfg.get('category', ''), 'replays': meta.get('replays', 0), 'recorded': meta.get('recorded', 0),
                          'icons': cfg.get('_index_icons', []), 'roster': cfg.get('_roster', ''), 'banner': cfg.get('_banner', ''),
                          'group': cfg.get('group', ''), 'group_text': cfg.get('group_text', ''), 'group_label': cfg.get('group_label', ''), 'group_order': cfg.get('group_order', 0)}
    with open(path, 'w') as f:
        json.dump(pages, f, indent=1, sort_keys=True)
    write_site_index(site_dir)


def group_slug(name):
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')


def imgs_to_backgrounds(fragment):
    """The page CSS draws images as <i> with a background (see make_self_contained); do the same for a fragment whose
    <img src> already points into assets/img/."""
    def swap(match):
        attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group(1)))
        out = f'<i class="{attrs.get("class", "")}" role="img" style="background-image:url({attrs["src"]})"'
        for key, attr in (('alt', 'aria-label'), ('title', 'title')):
            if key in attrs:
                out += f' {attr}="{attrs[key]}"'
        return out + '></i>'
    return re.sub(r'<img\b([^>]*)>', swap, fragment)


def write_group_page(site_dir, name, members):
    """<site_dir>/<slug>.html: one card per page in the group (its label, replay count, and the characters it used)."""
    cards = ''.join(
        f'<a class="entry" href="{html.escape(p["page"])}"><span class="name">{html.escape(p.get("group_label") or p["title"])}</span>'
        f'<span class="count">{p["replays"]} replays</span>'
        + (f'<p class="blurb">{html.escape(p["group_text"])}</p>' if p.get('group_text') else '')
        + (f'<div class="roster-box"><div class="team">{imgs_to_backgrounds(p["roster"])}</div></div>' if p.get('roster') else '') + '</a>'
        for p in members)
    banner = next((p['banner'] for p in members if p.get('banner')), '')   # a time-limited code shown on every page of the group
    css = PAGE_CSS + BANNER_CSS + (
        '.list{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;margin-top:20px}'
        '.entry{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;background:var(--card);border:1px solid var(--border);'
        'border-radius:var(--radius);padding:14px 18px;color:inherit;text-decoration:none;transition:border-color .15s}'
        '.entry:hover{border-color:var(--accent)}.entry .name{font-size:17px;font-weight:600}.entry .count{font-size:13px;color:var(--muted)}'
        '.blurb{flex:1 1 100%;margin:4px 0 0;line-height:1.55;color:var(--muted);font-size:15px}'
        '.roster-box{flex:1 1 100%;margin-top:10px}.roster-box .team{flex-wrap:wrap;row-gap:12px;align-items:flex-start}'
        + ''.join(f'.halo-{i}{{border-radius:50%;box-shadow:0 0 8px 3px {color}}}' for i, (_, color) in enumerate(QUEST_TIERS)) +
        '.back{font-size:13px;color:var(--muted);text-decoration:none}.back:hover{color:var(--accent)}')
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(name)}</title>'
            '<link rel="stylesheet" href="assets/fonts.css">'
            f'<style>{css}</style></head><body><main>{imgs_to_backgrounds(banner)}<header><a class="back" href="index.html">&larr; All replays</a>'
            f'<h1>{html.escape(name)}</h1></header><div class="list">{cards}</div></main></body></html>')
    with open(os.path.join(site_dir, group_slug(name) + '.html'), 'w') as f:
        f.write(add_referral(page))


def write_site_index(site_dir):
    """<site_dir>/index.html: the pages in pages.json grouped by category (quests, then Extremis, then the rest, each
    heading in INDEX_CATEGORIES order), newest first inside a category. "Newest" is the page's most recently recorded
    replay; the recording clock is not trusted enough to show as a date."""
    pages = list(json.load(open(os.path.join(site_dir, 'pages.json'))).values())
    order = [heading for _, heading in INDEX_CATEGORIES]
    headings = sorted({page_category(p) for p in pages}, key=lambda h: (order.index(h) if h in order else len(order), h))
    sections = []
    for heading in headings:
        def icon_rows(p):
            return ''.join(f'<span class="icons{" row2" if n else ""}">{"".join(row)}</span>' for n, row in enumerate(p.get('icons', [])) if row)

        def single(p):
            return (f'<a class="entry" href="{html.escape(p["page"])}"><span class="name">{html.escape(p["title"])}</span>'
                    + (f'<span class="by">by {html.escape(p["author"])}</span>' if p.get('author') else '')
                    + f'<span class="count">{p["replays"]} replays</span>' + icon_rows(p) + '</a>')

        def grouped(name, members):
            members = sorted(members, key=lambda p: (p.get('group_order', 0), p['title']))
            write_group_page(site_dir, name, members)
            return (f'<a class="entry" href="{group_slug(name)}.html"><span class="name">{html.escape(name)}</span>'
                    + (f'<span class="by">by {html.escape(members[0]["author"])}</span>' if members[0].get('author') else '')
                    + f'<span class="count">{len(members)} replay lists, {sum(p["replays"] for p in members)} replays</span>'
                    + icon_rows(members[0]) + '</a>')

        # Pages sharing a "group" within a category fold into one card that opens a page of its own listing each page.
        items = {}
        for p in (p for p in pages if page_category(p) == heading):
            key = ('g', p['group']) if p.get('group') else ('p', p['page'])
            items.setdefault(key, []).append(p)
        ordered = sorted(items.items(), key=lambda kv: max(p['recorded'] for p in kv[1]), reverse=True)
        cards = ''.join(grouped(k[1], v) if k[0] == 'g' and len(v) > 1 else single(v[0]) for k, v in ordered)
        sections.append(f'<section><h2>{html.escape(heading)}</h2><div class="list">{cards}</div></section>')
    css = PAGE_CSS + (
        'h2{margin:28px 0 12px;font-size:18px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--accent)}'
        '.list{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px}'
        '.entry{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;background:var(--card);border:1px solid var(--border);'
        'border-radius:var(--radius);padding:14px 18px;color:inherit;text-decoration:none;transition:border-color .15s}'
        'details.group{display:block}details.group[open]{grid-column:1 / -1}'
        'details.group>summary{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;cursor:pointer;list-style:none}'
        'details.group>summary::-webkit-details-marker{display:none}'
        'details.group>summary .name::after{content:"\\25B8";margin-left:8px;color:var(--accent)}'
        'details.group[open]>summary .name::after{content:"\\25BE"}'
        '.subs{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;padding-top:12px;border-top:1px solid var(--border)}'
        '.sub{display:flex;flex-direction:column;gap:2px;padding:8px 14px;border:1px solid var(--border);border-radius:var(--radius);color:inherit;text-decoration:none}'
        '.sub:hover{border-color:var(--accent)}.sub b{font-size:15px}.sub span{font-size:12px;color:var(--muted)}'
        '.entry:hover{border-color:var(--accent)}.entry .name{font-size:17px;font-weight:600;flex:1 1 100%}'
        '.entry .by,.entry .count{font-size:13px;color:var(--muted)}'
        '.entry .icons{flex:1 1 100%;display:flex;align-items:flex-start;gap:12px;margin-top:6px}'
        '.ic .art{height:56px;display:flex;align-items:center}'
        '.entry .icons.row2{margin-top:0;align-items:center;gap:6px}.row2 .mini{object-fit:contain}.row2 .mini.round{border-radius:50%}'
        '.row2 .vs{font-size:13px;font-weight:600;color:var(--muted);margin:0 4px;text-transform:lowercase}'
        '.ic{position:relative;display:flex;flex-direction:column;align-items:center;gap:3px}'
        '.ic .cap{font-size:11px;color:var(--muted);letter-spacing:.03em}'
        '.ic img.round{width:52px;height:52px;border-radius:50%}.ic img.plain{width:52px;height:52px;object-fit:contain}'
        '.reward{position:relative;flex:none}.reward img{position:absolute}'
        '.reward.shard{width:60px;height:53px}.reward.shard>img:first-child{inset:0;width:100%;height:100%}'
        '.reward .shard-portrait{width:36px;height:36px;left:12px;top:8.5px;border-radius:50%}'
        '.reward.upgrade{width:52px;height:52px}.reward .up-bg{inset:3px;width:46px;height:46px}'
        '.reward .up-icon{inset:8px;width:36px;height:36px}.reward .up-frame{inset:0;width:100%;height:100%}')
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Tacticus replays</title>'
            '<link rel="stylesheet" href="assets/fonts.css">'
            f'<style>{css}</style></head><body><main><header><h1>Tacticus replays</h1></header>{"".join(sections)}</main></body></html>')
    with open(os.path.join(site_dir, 'index.html'), 'w') as f:
        f.write(add_referral(page))


def main(config_path):
    config_path = os.path.expanduser(config_path)
    cfg = json.load(open(config_path))
    base = os.path.dirname(os.path.abspath(config_path))
    path = lambda key: os.path.join(base, os.path.expanduser(cfg[key]))   # relative paths are relative to the config
    # "site_dir" + "page": write <site_dir>/<page> (e.g. kimm-quest.html) and the shared <site_dir>/assets/, instead of a
    # self-contained <out_dir>/index.html.
    site_dir = path('site_dir') if cfg.get('site_dir') else None
    if site_dir and not cfg.get('page'):
        sys.exit('"site_dir" needs "page", the file name inside it (e.g. "kimm-quest.html")')
    with tempfile.TemporaryDirectory() as work_dir:
        page = make_self_contained(build_page(cfg, path('replays_dir'), path('assets_dir'), path('csv'), work_dir), work_dir, site_dir)
        if site_dir:   # the home page's icons, as <img> pointing at the shared assets
            def site_img(match):
                src = html.unescape(match.group(2))
                data, mime = image_bytes(os.path.join(work_dir, src), src.split('/')[0])
                return f'{match.group(1)}assets/img/{store_site_image(site_dir, data, mime)}"'
            cfg['_roster'] = re.sub(r'(<img\b[^>]*?src=")([^"]*)"', site_img, cfg.get('_roster', ''))
            cfg['_banner'] = re.sub(r'(<img\b[^>]*?src=")([^"]*)"', site_img, cfg.get('_banner', ''))
            cfg['_index_icons'] = [[re.sub(r'(<img\b[^>]*?src=")([^"]*)"', site_img, f) for f in row] for row in cfg.get('_index_icons', [])]
    out_dir = site_dir or path('out_dir')
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, cfg['page'] if site_dir else 'index.html')
    with open(out_path, 'w') as f:
        f.write(add_viewer(add_referral(page)))
    print(f'{len(page) / 1e6:.2f} MB -> {out_path}')
    if site_dir:
        update_site_index(site_dir, cfg)
        print(f'updated {os.path.join(site_dir, "index.html")}')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--index':   # rewrite <site_dir>/index.html from <site_dir>/pages.json
        write_site_index(os.path.expanduser(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == '--referral':   # add the referral card to every page already in <site_dir>
        for name in sorted(os.listdir(os.path.expanduser(sys.argv[2]))):
            if name.endswith('.html'):
                f = os.path.join(os.path.expanduser(sys.argv[2]), name)
                text = open(f).read()
                if add_viewer(add_referral(text)) != text:
                    open(f, 'w').write(add_viewer(add_referral(text)))
                    print('added to', name)
    elif len(sys.argv) != 2:
        sys.exit(__doc__)
    else:
        main(sys.argv[1])
