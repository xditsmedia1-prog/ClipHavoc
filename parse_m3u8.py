import urllib.request
import re

# Fetch audio playlist
audio_url = "https://manifest.googlevideo.com/api/manifest/hls_playlist/expire/1795037339/ei/O8T9asqbN9fi9fwPyYvT6QU/ip/106.214.8.114/id/qSyo5d-dVzA.2/itag/234/source/yt_live_broadcast/requiressl/yes/ratebypass/yes/live/1/sgoap/gir%3Dyes%3Bitag%3D140/sgovp/gir%3Dyes%3Bitag%3D136/hls_chunk_host/rr1---sn-cvh76nez.googlevideo.com/playlist_type/DVR/initcwndbps/1172500/mh/9x/mm/32/mn/sn-cvh76nez/ms/lv/mv/m/mvi/1/pl/23/dover/14/keepalive/yes/mt/1795015383/sparams/expire,ei,ip,id,itag,source,requiressl,ratebypass,live,sgoap,sgovp,playlist_type,initcwndbps,mh,mm,mn,ms,mv,mvi,pl,dover/sig/AJfQdSswRAIgXQh4JkZ-vI4a-W08L56402Wk31d3eBw1YJ_UvO6XnZcCIEu42kI14Y_o310Q6uWpBqf_bL6eN2L8s86dZ-P_m0fT/lsparams/hls_chunk_host,mh,mm,mn,ms,mv,mvi,pl,initcwndbps/lsig/AG3C_xAwRQIhAIQhU5W5t_dF8_P57s1652sF4zQ93Y5N2b77Q2e3W7rCAiAcq59pD8o5fN_1p74t0_jY1V_o0zQ3zN4B9X3y2k5Y8g%3D%3D/playlist/index.m3u8"

req = urllib.request.Request(audio_url, headers={'User-Agent': 'Mozilla/5.0'})
try:
    with urllib.request.urlopen(req) as resp:
        content = resp.read().decode('utf-8')
    print("Playlist lines:", len(content.splitlines()))
    durations = [float(x) for x in re.findall(r'#EXTINF:([\d\.]+),', content)]
    print(f"Number of chunks: {len(durations)}")
    print(f"Total buffer duration in m3u8: {sum(durations)}s (~{sum(durations)/60:.1f} minutes, ~{sum(durations)/3600:.2f} hours)")
    
    # Check sequence number
    seq = re.search(r'#EXT-X-MEDIA-SEQUENCE:(\d+)', content)
    if seq:
        print("Media sequence:", seq.group(1))
except Exception as e:
    print("Error:", e)
