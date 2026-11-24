import json
import re

with open('output/candidates/subs_LMbea5SozeM.hi.json3', 'r', encoding='utf-8') as f:
    hi_data = json.load(f)

events = []
for ev in hi_data.get('events', []):
    t_start = ev.get('tStartMs', 0) / 1000.0
    d_ms = ev.get('dDurationMs', 0) / 1000.0
    segs = ev.get('segs', [])
    txt = ''.join(s.get('utf8', '') for s in segs).strip()
    if txt and txt != '\n':
        events.append({'start': t_start, 'end': t_start + d_ms, 'text': txt})

COMEDY_KEYWORDS = [
    'ओ भाई', 'अरे भाई', 'मर गया', 'चीटिंग', 'पुलिस', 'भागो', 'बचाओ',
    'क्या कर रहा', 'पागल', 'अरे अरे', 'हंसी', 'हंस', 'क्रैश', 'उड़ गया',
    'गाड़ी', 'ठुक', 'हे भगवान', 'अरे यार', 'अरे रे', 'गया गया', 'खत्म',
    'मजा', 'मजाक', 'साले', 'मरेगा', 'रुको रुको', 'रुको', 'भाग', 'डर',
    'चोरी', 'गोली', 'मार दिया', 'साला', 'कूद', 'फंस गया', 'फंसा', 'अरे नहीं'
]

window_dur = 35.0
hop = 5.0
max_time = events[-1]['end'] if events else 0

candidates = []

t = 180.0
while t + window_dur <= max_time - 180.0:
    t_end = t + window_dur
    window_evs = [e for e in events if not (e['end'] < t or e['start'] > t_end)]
    full_text = ' '.join(e['text'] for e in window_evs)
    
    kw_hits = sum(full_text.count(kw) for kw in COMEDY_KEYWORDS)
    word_count = len(full_text.split())
    
    # Calculate score
    score = (kw_hits * 3.5) + (word_count * 0.12)
    
    if kw_hits >= 4 and word_count >= 30:
        candidates.append({
            'start': round(t, 2),
            'end': round(t_end, 2),
            'score': round(score, 2),
            'kw_hits': kw_hits,
            'words': word_count,
            'text': full_text
        })
    t += hop

candidates.sort(key=lambda x: x['score'], reverse=True)

# Deduplicate overlapping clips
deduped = []
for c in candidates:
    if not any(abs(c['start'] - d['start']) < 60.0 for d in deduped):
        deduped.append(c)
    if len(deduped) >= 15:
        break

print(f"Top {len(deduped)} Comedy Reaction Moments Found:\n")
for i, c in enumerate(deduped, 1):
    m_s = int(c['start'] // 60)
    s_s = int(c['start'] % 60)
    m_e = int(c['end'] // 60)
    s_e = int(c['end'] % 60)
    print(f"[{i}] {m_s:02d}:{s_s:02d} - {m_e:02d}:{s_e:02d} ({c['start']}s - {c['end']}s)")
    print(f"    Score: {c['score']} | Keywords: {c['kw_hits']} | Words: {c['words']}")
    print(f"    Snippet: {c['text'][:150]}...\n")
