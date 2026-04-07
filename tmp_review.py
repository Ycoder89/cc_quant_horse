import sqlite3

conn = sqlite3.connect(r'D:\Python_Projects\cc_quant_horse\data\db\trade_log.db')
cols = [r[1] for r in conn.execute("PRAGMA table_info(fills)").fetchall()]

print("=== 非常规策略标签的成交（EOD/空字符串）===")
rows = conn.execute(
    "SELECT * FROM fills WHERE strategy NOT IN ('vwap_revert_mes_1min','swing_revert_spy_15min','orb_tsla_5min') ORDER BY timestamp"
).fetchall()
for r in rows:
    print(dict(zip(cols, r)))

print("\n=== VWAP 各日每日已实现PnL ===")
rows = conn.execute("""
    SELECT DATE(timestamp) as day, SUM(realized_pnl) as daily_pnl, COUNT(*) as fills
    FROM fills WHERE strategy='vwap_revert_mes_1min'
    GROUP BY DATE(timestamp) ORDER BY day
""").fetchall()
for r in rows:
    print(f"  {r[0]}: daily_pnl={r[1]:>8.2f}  fills={r[2]}")

print("\n=== 日期为空或NULL的成交 ===")
rows = conn.execute("SELECT COUNT(*) FROM fills WHERE timestamp IS NULL OR timestamp=''").fetchall()
print(f"  空timestamp: {rows[0][0]}")

print("\n=== 日志heartbeat目录检查 ===")
import os
hb_dir = r'D:\Python_Projects\cc_quant_horse\logs'
if os.path.exists(hb_dir):
    files = [f for f in os.listdir(hb_dir) if 'heartbeat' in f or 'session' in f]
    print(f"  heartbeat/session 文件: {files}")
else:
    print("  logs/ 目录不存在")

conn.close()
