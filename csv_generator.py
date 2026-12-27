import pandas as pd
import numpy as np

src = pd.read_csv("transactions.csv")
rng = np.random.default_rng(42)

n = len(src)
channels = src["channel"].value_counts(normalize=True)
cities = src["city"].value_counts(normalize=True)

accounts = [f"ACC{i:04d}" for i in range(1, 221)]
ages = {a: int(rng.integers(1, 2900)) for a in accounts}

timestamps = pd.date_range("2026-12-01 00:05:00", "2026-12-27 23:50:00", periods=n)
timestamps = timestamps + pd.to_timedelta(rng.integers(-1800, 1800, size=n), unit="s")
timestamps = np.sort(timestamps)

senders = rng.choice(accounts, size=n)
receivers = rng.choice(accounts, size=n)
same_mask = senders == receivers
receivers[same_mask] = np.roll(senders, 1)[same_mask]

amounts = np.round(rng.lognormal(mean=9.4, sigma=1.1, size=n) / 10) * 10
amounts = np.clip(amounts, 1000, 3500000).astype(int)

df = pd.DataFrame({
    "transaction_id": [f"T{i+1:06d}" for i in range(n)],
    "timestamp": pd.to_datetime(timestamps).strftime("%Y-%m-%d %H:%M:%S"),
    "sender_account": senders,
    "receiver_account": receivers,
    "amount": amounts,
    "channel": rng.choice(channels.index, size=n, p=channels.values),
    "city": rng.choice(cities.index, size=n, p=cities.values),
    "sender_account_age_days": [ages[a] for a in senders],
})

df.to_csv("transactions.csv", index=False)
print("Saved transactions.csv:", df.shape)
print(df.head(5).to_string(index=False))
