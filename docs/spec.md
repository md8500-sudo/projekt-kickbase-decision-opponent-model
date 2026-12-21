# Spezifikation: Gegner-Ledger & Bieter-Profiling (Meilenstein 1)

Dieses Dokument beschreibt die fachlichen Annahmen, Datenflüsse und Korrekturmechanismen des Schatten-Kontostands-Ledgers (`src/ledger/cash_ledger.py`) und des Bieter-Profilers (`src/ledger/bidder_profiler.py`).

---

## 1. Schatten-Kontostand als Intervall (`cash_low`, `cash_mid`, `cash_high`)

Da in Kickbase nicht alle Zahlungsströme von Gegnern exakt beobachtbar sind (z. B. genaue Kickbase-Ankaufsangebote bei Verkäufen an den Computer, verdeckte Transferpreise oder tägliche Login-Boni), wird der Kontostand jedes Managers nicht als einzelner Punktwert, sondern als **Intervall** geführt:

$$\text{cash\_low} \le \text{cash\_mid} \le \text{cash\_high}$$

- **`cash_low`**: Konservative Untergrenze (Pessimistisches Szenario für den Gegner: maximale Ausgaben, minimale Einnahmen).
- **`cash_mid`**: Erwartungswert / Punktschätzung für Entscheidungen.
- **`cash_high`**: Optimistische Obergrenze (Maximale Kaufkraft des Gegners; wichtig zur Abschätzung der maximalen Biet-Konkurrenz).

Die Differenz `uncertainty_spread = cash_high - cash_low` quantifiziert die aktuelle Schätzunsicherheit pro Manager.

---

## 2. Fortschreibungsregeln

### 2.1 Käufe (`BUY_FROM_MARKET`, `MANAGER_TO_MANAGER`)

- **Beobachteter Kaufpreis (`price != None`)**:
  Alle drei Grenzen werden exakt um `price` reduziert:
  $$\Delta_{\text{low}} = \Delta_{\text{mid}} = \Delta_{\text{high}} = -\text{price}$$

- **Unbeobachteter Kaufpreis (`price == None`)**:
  Die Kaufkosten werden über einen Overpay-Korridor $[o_{\text{low}}, o_{\text{mid}}, o_{\text{high}}]$ geschätzt:
  - Standardmäßig aus `LeagueConfig` (`unknown_buy_overpay_low`, `unknown_buy_overpay_mid`, `unknown_buy_overpay_high`).
  - Optional verfeinert über das `BidderProfile` des Käufers (sofern `sample_size >= min_profile_samples`):
    $o_{\text{mid}} = \mu_{\text{overpay}}$, $o_{\text{low}} = \max(-0.05, \mu - \sigma)$, $o_{\text{high}} = \mu + \sigma$.
  - Da **höhere Kosten zu weniger Restbudget** führen, gilt überkreuz:
    $$\Delta_{\text{low}} = -\text{round}(\text{MV} \cdot (1 + o_{\text{high}}))$$
    $$\Delta_{\text{mid}} = -\text{round}(\text{MV} \cdot (1 + o_{\text{mid}}))$$
    $$\Delta_{\text{high}} = -\text{round}(\text{MV} \cdot (1 + o_{\text{low}}))$$

### 2.2 Verkäufe an Kickbase (`SELL_TO_MARKET`)

Kickbase unterbreitet beim Verkauf an den Computer typischerweise Angebote leicht um den aktuellen Marktwert (Standardkonfiguration: `-1.0 %` bis `+1.0 %`).

- **Beobachteter Verkaufspreis (`price != None`)**:
  $$\Delta_{\text{low}} = \Delta_{\text{mid}} = \Delta_{\text{high}} = +\text{price}$$

- **Unbeobachteter Verkaufspreis (`price == None`)**:
  $$\Delta_{\text{low}} = +\text{round}(\text{MV} \cdot (1 - v_{\text{low}}))$$
  $$\Delta_{\text{mid}} = +\text{round}(\text{MV} \cdot (1 + v_{\text{mid}}))$$
  $$\Delta_{\text{high}} = +\text{round}(\text{MV} \cdot (1 + v_{\text{high}}))$$

### 2.3 Manager-zu-Manager-Transfers (`MANAGER_TO_MANAGER`)

- Käufer zahlt `price` (oder geschätzten Kaufkorridor).
- Verkäufer erhält `price` (oder geschätzten Verkaufskorridor: `low` = niedrigster geschätzter Preis, `high` = höchster geschätzter Preis).

### 2.4 Spieltagsprämien (`MatchdayReward`)

$$\text{total\_reward} = \text{points\_bonus} + \text{rank\_bonus} + \text{achievement\_bonus}$$

- `points_bonus`: `explicit_points_bonus` falls angegeben, sonst `max(0, points) * config.points_reward_per_point` (Standard: `1.000 € / Punkt`).
- `rank_bonus`: explizit angegeben oder aus `config.matchday_rank_bonuses[rank]`.
- Optional kann `config.unobserved_matchday_bonus_high > 0` gesetzt werden, um unbekannte Spieltags-Achievements konservativ in `cash_high` abzubilden.

### 2.5 Tägliche Login-Boni (optional)

Über `apply_daily_login_bonus(manager_id, days, ...)`:
- `cash_low` erhält `0` (Manager könnte sich nicht eingeloggt haben).
- `cash_mid` erhält `round(days * daily_login_bonus * daily_login_attendance_mid)`.
- `cash_high` erhält `days * daily_login_bonus`.

---

## 3. Drift-Korrektur (Anker-Mechanismen)

Über mehrere Spieltage akkumulieren kleine Unschärfen. Das Ledger nutzt harte Kickbase-Spielregeln als **Anker**, um Drift automatisch zu korrigieren und jede Korrektur im `drift_history`-Log festzuhalten:

### 3.1 Spieltags-Anpfiff-Anker (`kickoff_non_negative`)
In Kickbase erhält ein Manager am Spieltag **nur dann Punkte**, wenn sein Kontostand bei Spieltags-Anpfiff $\ge 0$ war.
- Wenn ein `MatchdayReward` signalisiert, dass der Manager gepunktet hat (`scored_at_kickoff == True` oder `points > 0`), wird **vor Gutschrift der Prämie** geprüft:
  - Ist `cash_low < 0`, wird `cash_low = 0` gesetzt.
  - Ist `cash_mid < 0`, wird `cash_mid = 0` gesetzt.
  - Ist `cash_high < 0`, wird `cash_high = 0` gesetzt.
- Die Differenz `delta_mid` wird zu `drift_correction_total` addiert.

### 3.2 Solvenz- / Dispo-Anker (`solvency_credit_limit`)
In Kickbase darf ein Manager während der Woche maximal bis zu einem Anteil seines Kaderwerts ins Minus gehen (Standard: `max_debt_ratio = 0.33`, also mindestens `min_cash = -int(squad_value * 0.33)`).
- Führt ein Manager einen bestätigten Kauf aus und fällt danach eine Intervallgrenze unter `min_cash` (bei bekanntem `squad_value > 0`), wird die Grenze auf `min_cash` angehoben.
- Das verhindert, dass unterschätzte Boni das Schatten-Konto unter die technisch mögliche Kreditlinie drücken.

### 3.3 Explizites Anchoring (`anchor_balance`)
Ist der exakte Kontostand bekannt (z. B. beim eigenen Manager oder nach manueller Kalibrierung), setzt `anchor_balance` das Intervall exakt auf `[exact_cash, exact_cash, exact_cash]` und protokolliert die Abweichung.

---

## 4. Bieter-Profiling (`src/ledger/bidder_profiler.py`)

Für jeden Manager werden aus historischen Kauf-Transfers mit bekanntem Preis (`price != None`, `market_value > 0`) folgende Kennzahlen berechnet:

1. **`avg_overpay_pct`**: Arithmetisches Mittel von $\frac{\text{price} - \text{MV}}{\text{MV}}$.
2. **`std_overpay_pct`**: Stichproben-Standardabweichung (`statistics.stdev`, $n-1$) der Overpay-Raten (`0.0` bei $n < 2$).
3. **`max_bid_ratio`**: Maximal beobachtetes Verhältnis $\max\left(\frac{\text{price}}{\text{MV}}\right)$ (`1.0` bei $n = 0$).
4. **`pos_bias`**: Positionsabhängige Abweichung vom eigenen Durchschnitt:
   $$\text{pos\_bias}[p] = \overline{\text{overpay}}_{p} - \text{avg\_overpay\_pct}$$
   Positive Werte zeigen eine erhöhte Zahlungsbereitschaft für Position $p$ (z. B. Stürmer-Knappheit).
5. **`deadline_panic_factor`**: Differenz zwischen durchschnittlichem Overpay kurz vor Deadline (`hours_to_deadline <= deadline_panic_threshold_hours`, Standard: `24.0 h`) und normalen Käufen (`hours_to_deadline > threshold`). Fehlt eine der beiden Gruppen, ist der Wert `0.0`.

Über `BidderProfile.estimate_expected_bid(market_value, position, hours_to_deadline)` lässt sich daraus direkt ein erwartetes Konkurrenzgebot ableiten.
