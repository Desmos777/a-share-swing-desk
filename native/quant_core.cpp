#include <algorithm>
#include <array>
#include <atomic>
#include <charconv>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <limits>
#include <memory>
#include <mutex>
#include <string_view>
#include <thread>
#include <unordered_map>
#include <vector>

namespace {

enum Field : int {
    F_HAS = 0, F_OP, F_HI, F_LO, F_CL, F_VOL, F_DIV, F_BONUS,
    F_SCALE, F_ADJ_CL, F_ADJ_HI, F_ADJ_LO,
    F_DIF, F_DEA, F_HIST, F_CCI, F_RSI, F_K, F_D, F_J, F_ATR,
    F_MA10, F_MA20, F_MA40, F_MA60, F_MA20_PRIOR, F_MA60_PRIOR, F_MA20_INDEX_PRIOR,
    F_HIGH60, F_LOW10, F_LOW10_PRIOR, F_PEAK, F_PULLBACK_LOW, F_PULLBACK_DEPTH,
    F_TOUCHED, F_RECENT_HIGH, F_VOL5_SUM_PRIOR, F_AVG_TURNOVER,
    F_ABOVE20, F_VALID20, F_FACTOR_VALID, F_MOMENTUM, F_VOLATILITY, F_VOLUME_RATIO,
    F_BEST_RET, F_WORST_RET,
    F_WAVE_TAG, F_WAVE_UP, F_WAVE_ENTRY, F_WAVE_EXIT,
    F_WAVE_MA10, F_WAVE_MA20, F_WAVE_MA40, F_WAVE_PEAK, F_WAVE_DEPTH, F_WAVE_CLOSE,
    F_PREV_CL, F_NEXT_STOP_ADJ, F_TRAILING_STOP_ADJ, F_STOP_DISTANCE,
    F_REWARD_RISK, F_TREND_STRENGTH, F_RAW_LOW10,
    F_RAW_TRAILING_STOP_UNROUNDED, F_RAW_NEXT_STOP_UNROUNDED, F_DISTANCE_MA20,
    F_VOLUME_RATIO_5,
    F_PREV_CELL, F_BARS_COUNT,
    F_COUNT
};

enum EvalField : int {
    E_VALID = 0, E_OPEN, E_CLOSE, E_MA10, E_MA20, E_MA40, E_MA60, E_MA20_SLOPE,
    E_ATR, E_CCI, E_CCI_PREV, E_DIF, E_DEA, E_HIST, E_HIST_PREV,
    E_MACD_DIR, E_MACD_CROSS, E_CCI_ZONE,
    E_UPTREND, E_PULLBACK_DEPTH, E_DISTANCE_MA20, E_PULLBACK_ZONE, E_CONFIRM,
    E_ABOVE_ENTRY_MA, E_BELOW_ENTRY_CAP, E_BUY_READY, E_T_BUYBACK, E_T_SELL,
    E_STRONG_OVERHEAT, E_OVERSOLD, E_LOW_ZONE, E_OVERBOUGHT, E_STOP_HIT,
    E_BREAKDOWN, E_BROKEN, E_VOLUME_RATIO, E_AVERAGE_TURNOVER, E_STOP_DISTANCE,
    E_REWARD_RISK, E_TREND_STRENGTH, E_HIGH20, E_HIGH60, E_LOW10, E_STOP,
    E_TRAILING_STOP, E_BUY_LOW, E_BUY_HIGH, E_SELL_LOW, E_SELL_HIGH,
    E_AMOUNT_OK, E_DATA_BARS,
    E_RANKED, E_TREND_RANK, E_REWARD_RANK, E_OVERSOLD_RANK, E_VOLUME_RANK, E_SCORE,
    E_COUNT
};

struct BarBlock {
    const char* data;
    std::size_t size;
};

struct Adjustment {
    int cell;
    double dividend;
    double bonus;
};

struct FactorScore {
    double momentum;
    double volatility;
    double volume;
    double score;
};

enum FactType : int { EQUITY, PROFIT, DISTRIBUTION };

struct FinancialEvent {
    int code;
    int kind;
    int visible;
    int period;
    int expiry;
    double value;
    double bonus;
};

struct Valuation {
    double pe;
    double yield_rate;
    int period;
    int usable;
    int equity;
};

struct FinancialHistory {
    std::vector<const FinancialEvent*> equity;
    std::vector<const FinancialEvent*> profits;
    std::vector<const FinancialEvent*> distributions;
};

struct Panel {
    int codes = 0;
    int days = 0;
    int threads = 0;
    std::size_t total = 0;
    std::vector<std::vector<double>> fields;
};

using Calendar = std::unordered_map<std::string_view, int>;

bool decode_block(Panel& panel, int code, const Calendar& calendar, const BarBlock& block) {
    if (!block.data || block.size < 2) return false;
    std::string_view input(block.data, block.size);
    if (!input.starts_with('[') || !input.ends_with(']')) return false;
    input.remove_prefix(1);
    input.remove_suffix(1);
    const int base = code * panel.days;
    bool found = false;
    while (!input.empty()) {
        if (input.size() < 14 || !input.starts_with("[\"") || input[12] != '"') return false;
        const auto day = calendar.find(input.substr(2, 10));
        input.remove_prefix(13);
        const int cell = day == calendar.end() ? -1 : base + day->second;
        for (int field = F_OP; field <= F_VOL; ++field) {
            if (!input.starts_with(',')) return false;
            input.remove_prefix(1);
            std::int64_t value = 0;
            const auto parsed = std::from_chars(input.data(), input.data() + input.size(), value);
            if (parsed.ec != std::errc() || value < 0 || value > 9007199254740991LL ||
                (field != F_VOL && value == 0)) return false;
            input.remove_prefix(static_cast<std::size_t>(parsed.ptr - input.data()));
            if (cell >= 0) panel.fields[field][cell] = static_cast<double>(value);
        }
        if (!input.starts_with(']')) return false;
        input.remove_prefix(1);
        if (cell >= 0) {
            if (panel.fields[F_HAS][cell] != 0.0) return false;
            panel.fields[F_HAS][cell] = 1.0;
            found = true;
        }
        if (input.empty()) break;
        if (!input.starts_with(',') || input.size() == 1) return false;
        input.remove_prefix(1);
    }
    return found;
}

inline double sum_range(const std::vector<double>& values, int begin, int end) {
    double result = 0.0;
    for (int index = begin; index < end; ++index) result += values[index];
    return result;
}

inline double py_round(double value, int digits) {
    if (!std::isfinite(value)) return value;
    static constexpr double Scales[] = {1.0, 10.0, 100.0, 1000.0, 10000.0};
    if (digits >= 0 && digits <= 4) {
        const double scale = Scales[digits];
        const double scaled = value * scale;
        const double rounded = std::nearbyint(scaled);
        if (std::isfinite(scaled) && std::abs(scaled - rounded) <= 0.5 - 1e-9) {
            return rounded / scale;
        }
    }
    char buffer[128];
    const auto converted = std::to_chars(
        buffer, buffer + sizeof(buffer), value, std::chars_format::fixed, digits);
    if (converted.ec != std::errc()) return value;
    double result = value;
    const auto parsed = std::from_chars(buffer, converted.ptr, result);
    return parsed.ec == std::errc() ? result : value;
}

std::vector<double> ema_series(const std::vector<double>& values, int period) {
    std::vector<double> result(values.size(), 0.0);
    if (values.empty()) return result;
    const double alpha = 2.0 / (period + 1.0);
    result[0] = values[0];
    for (std::size_t index = 1; index < values.size(); ++index) {
        result[index] = alpha * values[index] + (1.0 - alpha) * result[index - 1];
    }
    return result;
}

inline double addition_error(double left, double right, double sum) {
    const double rounded_right = sum - left;
    return (left - (sum - rounded_right)) + (right - rounded_right);
}

double sample_stdev(const std::array<double, 20>& values) {
    const double count = static_cast<double>(values.size());
    double sum = 0.0;
    for (double value : values) sum += value;
    const double center = sum / count;
    double squares = 0.0;
    double residual = 0.0;
    double offsets = 0.0;
    for (double value : values) {
        const double delta = value - center;
        const double delta_error = addition_error(value, -center, delta);
        const double square = delta * delta;
        const double next = squares + square;
        residual += addition_error(squares, square, next) + std::fma(delta, delta, -square)
                  + 2.0 * delta * delta_error;
        offsets += delta;
        squares = next;
    }
    const double correction = offsets * offsets / count;
    const double centered = squares - correction;
    if (centered <= 0.0) return 0.0;
    residual += addition_error(squares, -correction, centered);
    const double divisor = count - 1.0;
    const double root = std::sqrt(centered / divisor);
    const double product = root * root;
    const double remainder = std::fma(-divisor, product, centered) + residual
                           - divisor * std::fma(root, root, -product);
    return root + remainder / (2.0 * divisor * root);
}

int configured_threads() {
    unsigned int hardware = std::thread::hardware_concurrency();
    if (hardware == 0) hardware = 1;
    int maximum = std::max(1, static_cast<int>(hardware / 2));
    char* text = nullptr;
    if (_dupenv_s(&text, nullptr, "SWING_MAX_THREADS") == 0 && text) {
        char* end = nullptr;
        const long requested = std::strtol(text, &end, 10);
        if (end && *end == '\0' && requested > 0) {
            maximum = std::min(maximum, static_cast<int>(std::min<long>(requested, 4096)));
        }
        std::free(text);
    }
    return std::max(1, maximum);
}

void compute_code(Panel& panel, int code_index) {
    const int days = panel.days;
    const std::size_t base = static_cast<std::size_t>(code_index) * static_cast<std::size_t>(days);
    auto& field = panel.fields;
    const auto& has_field = field[F_HAS];
    const auto& hi_field = field[F_HI];
    const auto& lo_field = field[F_LO];
    const auto& cl_field = field[F_CL];
    const auto& vol_field = field[F_VOL];
    const auto& div_field = field[F_DIV];
    const auto& bonus_field = field[F_BONUS];

    double last_raw = 0.0;
    double last_cell = -1.0;
    double bars_count = 0.0;
    for (int day = 0; day < days; ++day) {
        const std::size_t at = base + static_cast<std::size_t>(day);
        field[F_PREV_CL][at] = last_raw;
        field[F_PREV_CELL][at] = last_cell;
        if (has_field[at] > 0.5) {
            last_raw = cl_field[at];
            last_cell = static_cast<double>(at);
            bars_count += 1.0;
        }
        field[F_BARS_COUNT][at] = bars_count;
    }

    std::vector<int> cells;
    cells.reserve(static_cast<std::size_t>(days));
    for (int day = 0; day < days; ++day) {
        if (has_field[base + static_cast<std::size_t>(day)] > 0.5) {
            cells.push_back(day);
        }
    }
    const int count = static_cast<int>(cells.size());
    if (count == 0) return;

    std::vector<double> raw_high(count), raw_low(count), raw_close(count);
    std::vector<double> volumes(count), dividends(count), bonuses(count);
    for (int index = 0; index < count; ++index) {
        const std::size_t at = base + static_cast<std::size_t>(cells[index]);
        raw_high[index] = hi_field[at];
        raw_low[index] = lo_field[at];
        raw_close[index] = cl_field[at];
        volumes[index] = vol_field[at];
        dividends[index] = div_field[at];
        bonuses[index] = bonus_field[at];
    }

    std::vector<double> scale(count, 1.0);
    std::vector<double> closes(count), highs(count), lows(count);
    double running_scale = 1.0;
    double previous_raw = 0.0;
    bool has_previous = false;
    for (int index = 0; index < count; ++index) {
        if (has_previous && (dividends[index] != 0.0 || bonuses[index] != 0.0)) {
            const double factor = (1.0 - dividends[index] / previous_raw) / (1.0 + bonuses[index]);
            running_scale *= std::max(0.01, factor);
        }
        scale[index] = running_scale;
        closes[index] = raw_close[index] / running_scale / 100.0;
        highs[index] = raw_high[index] / running_scale / 100.0;
        lows[index] = raw_low[index] / running_scale / 100.0;
        previous_raw = raw_close[index];
        has_previous = true;
    }

    const auto ema12 = ema_series(closes, 12);
    const auto ema26 = ema_series(closes, 26);
    std::vector<double> dif(count), dea(count), hist(count);
    for (int index = 0; index < count; ++index) dif[index] = ema12[index] - ema26[index];
    dea = ema_series(dif, 9);
    for (int index = 0; index < count; ++index) hist[index] = 2.0 * (dif[index] - dea[index]);

    std::vector<double> cci(count, 0.0);
    for (int index = 13; index < count; ++index) {
        double total = 0.0;
        double typical = 0.0;
        for (int step = index - 13; step <= index; ++step) {
            const double value = (highs[step] + lows[step] + closes[step]) / 3.0;
            total += value;
            if (step == index) typical = value;
        }
        const double average = total / 14.0;
        double deviation = 0.0;
        for (int step = index - 13; step <= index; ++step) {
            const double value = (highs[step] + lows[step] + closes[step]) / 3.0;
            deviation += std::abs(value - average);
        }
        deviation /= 14.0;
        cci[index] = deviation ? (typical - average) / (0.015 * deviation) : 0.0;
    }

    std::vector<double> rsi(count, 0.0);
    double gain = 0.0;
    double loss = 0.0;
    for (int index = 1; index < count; ++index) {
        const double delta = closes[index] - closes[index - 1];
        if (index <= 14) {
            gain += std::max(delta, 0.0) / 14.0;
            loss += std::max(-delta, 0.0) / 14.0;
        } else {
            gain = (13.0 * gain + std::max(delta, 0.0)) / 14.0;
            loss = (13.0 * loss + std::max(-delta, 0.0)) / 14.0;
        }
        if (index >= 14) rsi[index] = (gain + loss) ? 100.0 * gain / (gain + loss) : 50.0;
    }

    std::vector<double> k_value(count, 0.0), d_value(count, 0.0), j_value(count, 0.0);
    double fast = 50.0;
    double slow = 50.0;
    for (int index = 8; index < count; ++index) {
        double highest = highs[index - 8];
        double lowest = lows[index - 8];
        for (int step = index - 7; step <= index; ++step) {
            highest = std::max(highest, highs[step]);
            lowest = std::min(lowest, lows[step]);
        }
        const double rsv = highest > lowest ? 100.0 * (closes[index] - lowest) / (highest - lowest) : 50.0;
        fast = (2.0 * fast + rsv) / 3.0;
        slow = (2.0 * slow + fast) / 3.0;
        k_value[index] = fast;
        d_value[index] = slow;
        j_value[index] = 3.0 * fast - 2.0 * slow;
    }

    std::vector<double> atr(count, 0.0);
    if (count >= 14) {
        std::vector<double> ranges(count, 0.0);
        ranges[0] = highs[0] - lows[0];
        for (int index = 1; index < count; ++index) {
            ranges[index] = std::max({
                highs[index] - lows[index],
                std::abs(highs[index] - closes[index - 1]),
                std::abs(lows[index] - closes[index - 1])
            });
        }
        atr[13] = sum_range(ranges, 0, 14) / 14.0;
        for (int index = 14; index < count; ++index) {
            atr[index] = (atr[index - 1] * 13.0 + ranges[index]) / 14.0;
        }
    }

    for (int index = 0; index < count; ++index) {
        const std::size_t at = base + static_cast<std::size_t>(cells[index]);
        field[F_SCALE][at] = scale[index];
        field[F_ADJ_CL][at] = closes[index];
        field[F_ADJ_HI][at] = highs[index];
        field[F_ADJ_LO][at] = lows[index];
        field[F_DIF][at] = dif[index];
        field[F_DEA][at] = dea[index];
        field[F_HIST][at] = hist[index];
        field[F_CCI][at] = cci[index];
        field[F_RSI][at] = rsi[index];
        field[F_K][at] = k_value[index];
        field[F_D][at] = d_value[index];
        field[F_J][at] = j_value[index];
        field[F_ATR][at] = atr[index];
    }

    std::vector<double> raw_closes_yuan(count);
    for (int index = 0; index < count; ++index) raw_closes_yuan[index] = raw_close[index] / 100.0;

    for (int index = 0; index < count; ++index) {
        const std::size_t at = base + static_cast<std::size_t>(cells[index]);
        if (index >= 5) {
            double volume_sum = 0.0;
            for (int step = index - 5; step < index; ++step) volume_sum += volumes[step];
            field[F_VOL5_SUM_PRIOR][at] = volume_sum;
            field[F_VOLUME_RATIO_5][at] = volume_sum ? volumes[index] / (volume_sum / 5.0) : 0.0;
        }
        if (index >= 19) {
            double turnover = 0.0;
            for (int step = index - 19; step <= index; ++step) {
                turnover += (raw_high[step] + raw_low[step] + raw_close[step]) / 3.0 * volumes[step];
            }
            field[F_AVG_TURNOVER][at] = turnover / 20.0;
            field[F_RAW_LOW10][at] = *std::min_element(raw_low.begin() + index - 9, raw_low.begin() + index + 1) / 100.0;
        }
        if (index < 69) continue;
        const double ma10 = sum_range(closes, index - 9, index + 1) / 10.0;
        const double ma20 = sum_range(closes, index - 19, index + 1) / 20.0;
        const double ma40 = sum_range(closes, index - 39, index + 1) / 40.0;
        const double ma60 = sum_range(closes, index - 59, index + 1) / 60.0;
        const double ma20_prior = sum_range(closes, index - 24, index - 4) / 20.0;
        const double ma60_prior = sum_range(closes, index - 69, index - 9) / 60.0;
        const double ma20_index_prior = sum_range(closes, index - 20, index) / 20.0;
        double high60 = highs[index - 59];
        double low10 = lows[index - 9];
        double low10_prior = lows[index - 10];
        for (int step = index - 58; step <= index; ++step) high60 = std::max(high60, highs[step]);
        for (int step = index - 8; step <= index; ++step) low10 = std::min(low10, lows[step]);
        for (int step = index - 9; step < index; ++step) low10_prior = std::min(low10_prior, lows[step]);

        double peak = highs[index - 20];
        int peak_index = index - 20;
        for (int step = index - 19; step < index; ++step) {
            if (highs[step] >= peak) {
                peak = highs[step];
                peak_index = step;
            }
        }
        double pullback_low = lows[peak_index + 1];
        for (int step = peak_index + 2; step <= index; ++step) {
            pullback_low = std::min(pullback_low, lows[step]);
        }
        const double pullback_depth = peak ? 1.0 - pullback_low / peak : 0.0;
        bool touched = false;
        const int touch_start = std::max(index - 2, peak_index + 1);
        for (int step = touch_start; step <= index; ++step) {
            if (lows[step] <= sum_range(closes, step - 9, step + 1) / 10.0) {
                touched = true;
                break;
            }
        }
        double recent_high = highs[index - 2];
        for (int step = index - 1; step <= index; ++step) recent_high = std::max(recent_high, highs[step]);

        const double close = closes[index];
        const double prior_stop = std::min(low10_prior, ma20_index_prior - 1.5 * atr[index - 1]) * 0.985;
        double next_stop = std::min(low10, ma20 - 1.5 * atr[index]) * 0.985;
        next_stop = std::min(next_stop, close * 0.995);
        const double stop_distance = std::max(0.005, 1.0 - std::min(next_stop, close * 0.995) / close);
        const double reward_risk = std::max(0.0, (peak - close) / std::max(close - next_stop, 0.001));
        const double trend_strength = (ma40 ? ma10 / ma40 - 1.0 : 0.0)
                                    + (ma20_prior ? ma20 / ma20_prior - 1.0 : 0.0);
        const double raw_close_yuan = raw_closes_yuan[index];
        const double raw_trailing = prior_stop * scale[index];
        const double raw_next = std::min(next_stop * scale[index], raw_close_yuan * 0.995);

        field[F_MA10][at] = ma10;
        field[F_MA20][at] = ma20;
        field[F_MA40][at] = ma40;
        field[F_MA60][at] = ma60;
        field[F_MA20_PRIOR][at] = ma20_prior;
        field[F_MA60_PRIOR][at] = ma60_prior;
        field[F_MA20_INDEX_PRIOR][at] = ma20_index_prior;
        field[F_HIGH60][at] = high60;
        field[F_LOW10][at] = low10;
        field[F_LOW10_PRIOR][at] = low10_prior;
        field[F_PEAK][at] = peak;
        field[F_PULLBACK_LOW][at] = pullback_low;
        field[F_PULLBACK_DEPTH][at] = pullback_depth;
        field[F_TOUCHED][at] = touched ? 1.0 : 0.0;
        field[F_RECENT_HIGH][at] = recent_high;
        field[F_NEXT_STOP_ADJ][at] = next_stop;
        field[F_TRAILING_STOP_ADJ][at] = prior_stop;
        field[F_STOP_DISTANCE][at] = stop_distance;
        field[F_REWARD_RISK][at] = reward_risk;
        field[F_TREND_STRENGTH][at] = trend_strength;
        field[F_RAW_TRAILING_STOP_UNROUNDED][at] = raw_trailing;
        field[F_RAW_NEXT_STOP_UNROUNDED][at] = raw_next;
        field[F_DISTANCE_MA20][at] = ma20 ? close / ma20 - 1.0 : 0.0;
    }

    for (int day = 19; day < days; ++day) {
        bool valid = true;
        bool has_action = false;
        for (int step = day - 19; step <= day; ++step) {
            const std::size_t at = base + static_cast<std::size_t>(step);
            if (has_field[at] <= 0.5 || vol_field[at] <= 0.0) {
                valid = false;
                break;
            }
            if (step > day - 19 && (div_field[at] != 0.0 || bonus_field[at] != 0.0)) {
                has_action = true;
            }
        }
        if (!valid) continue;
        const std::size_t at = base + static_cast<std::size_t>(day);
        field[F_VALID20][at] = 1.0;
        if (!has_action) {
            double raw_sum = 0.0;
            for (int step = day - 19; step <= day; ++step) {
                raw_sum += cl_field[base + static_cast<std::size_t>(step)];
            }
            field[F_ABOVE20][at] = cl_field[at] * 20.0 > raw_sum ? 1.0 : 0.0;
            continue;
        }
        double adjust_scale = 1.0;
        double previous_close = 0.0;
        bool has_previous_row = false;
        double adjusted_sum = 0.0;
        double adjusted_last = 0.0;
        for (int step = day - 19; step <= day; ++step) {
            const std::size_t current = base + static_cast<std::size_t>(step);
            const double dividend = div_field[current];
            const double bonus = bonus_field[current];
            if (has_previous_row && (dividend != 0.0 || bonus != 0.0)) {
                adjust_scale *= std::max(0.01, (1.0 - dividend / previous_close) / (1.0 + bonus));
            }
            const double adjusted = cl_field[current] / adjust_scale / 100.0;
            adjusted_sum += adjusted;
            adjusted_last = adjusted;
            previous_close = cl_field[current];
            has_previous_row = true;
        }
        field[F_ABOVE20][at] = adjusted_last * 20.0 > adjusted_sum + 1e-8 ? 1.0 : 0.0;
    }

    for (int day = 20; day < days; ++day) {
        bool valid = true;
        for (int step = day - 20; step <= day; ++step) {
            const std::size_t at = base + static_cast<std::size_t>(step);
            if (has_field[at] <= 0.5 || vol_field[at] <= 0.0) {
                valid = false;
                break;
            }
        }
        if (!valid) continue;
        std::array<double, 20> returns;
        double volume_sum = 0.0;
        double recent_volume = 0.0;
        double momentum = 1.0;
        for (int step = day - 19; step <= day; ++step) {
            const std::size_t previous = base + static_cast<std::size_t>(step - 1);
            const std::size_t current = base + static_cast<std::size_t>(step);
            const double change = (cl_field[current] * (1.0 + bonus_field[current]) + div_field[current])
                                  / cl_field[previous] - 1.0;
            returns[step - (day - 19)] = change;
            volume_sum += vol_field[current];
            if (step >= day - 4) recent_volume += vol_field[current];
            momentum *= 1.0 + change;
        }
        const double volatility = sample_stdev(returns);
        const std::size_t at = base + static_cast<std::size_t>(day);
        field[F_FACTOR_VALID][at] = 1.0;
        field[F_MOMENTUM][at] = momentum - 1.0;
        field[F_VOLATILITY][at] = volatility;
        field[F_VOLUME_RATIO][at] = volume_sum ? 4.0 * recent_volume / volume_sum : 0.0;
        field[F_BEST_RET][at] = *std::max_element(returns.begin(), returns.end());
        field[F_WORST_RET][at] = *std::min_element(returns.begin(), returns.end());
    }

    for (int day = 39; day < days; ++day) {
        bool valid = true;
        for (int step = day - 39; step <= day; ++step) {
            const std::size_t at = base + static_cast<std::size_t>(step);
            if (has_field[at] <= 0.5 || vol_field[at] <= 0.0) {
                valid = false;
                break;
            }
        }
        if (!valid) continue;
        double prices_close[40], prices_high[40], prices_low[40];
        double wave_scale = 1.0;
        for (int local = 39; local >= 0; --local) {
            const int step = day - 39 + local;
            const std::size_t current = base + static_cast<std::size_t>(step);
            prices_close[local] = cl_field[current] * wave_scale;
            prices_high[local] = hi_field[current] * wave_scale;
            prices_low[local] = lo_field[current] * wave_scale;
            if (local > 0 && (div_field[current] != 0.0 || bonus_field[current] != 0.0)) {
                const std::size_t previous = base + static_cast<std::size_t>(step - 1);
                wave_scale *= (1.0 - div_field[current] / cl_field[previous]) / (1.0 + bonus_field[current]);
            }
        }
        double sum10 = 0.0, sum20 = 0.0, sum40 = 0.0, prior20 = 0.0;
        for (int index = 30; index < 40; ++index) sum10 += prices_close[index];
        for (int index = 20; index < 40; ++index) sum20 += prices_close[index];
        for (int index = 0; index < 40; ++index) sum40 += prices_close[index];
        for (int index = 15; index < 35; ++index) prior20 += prices_close[index];
        const double ma10 = sum10 / 10.0;
        const double ma20 = sum20 / 20.0;
        const double ma40 = sum40 / 40.0;
        const double last = prices_close[39];
        const bool up = ma10 > ma20 && ma20 > ma40 && ma20 > prior20 / 20.0 && last > ma20;
        double peak = prices_high[19];
        for (int index = 20; index < 39; ++index) peak = std::max(peak, prices_high[index]);
        int peak_index = 19;
        for (int index = 19; index < 39; ++index) {
            if (prices_high[index] == peak) peak_index = index;
        }
        double pullback_low = prices_low[peak_index + 1];
        for (int index = peak_index + 2; index < 40; ++index) {
            pullback_low = std::min(pullback_low, prices_low[index]);
        }
        const double depth = 1.0 - pullback_low / peak;
        bool touched = false;
        const int touch_start = std::max(37, peak_index + 1);
        for (int index = touch_start; index < 40; ++index) {
            double touch_sum = 0.0;
            for (int step = index - 9; step <= index; ++step) touch_sum += prices_close[step];
            if (prices_low[index] <= touch_sum / 10.0) {
                touched = true;
                break;
            }
        }
        const double recent_high = std::max({prices_high[37], prices_high[38], prices_high[39]});
        const bool fading = recent_high >= peak * 0.99 && last <= recent_high * 0.98 && last < prices_close[38];
        const bool broken = last < ma20 || ma10 <= ma20;
        const bool pullback = 0.03 <= depth && depth <= 0.10 && touched;
        const bool confirmed = pullback && ma10 <= last && last <= ma10 * 1.02
                              && last > prices_close[38] && last <= peak * 0.98;
        int tag = 7;
        if (broken) tag = last < ma20 ? 1 : 2;
        else if (fading) tag = 3;
        else if (up && confirmed) tag = 4;
        else if (up && pullback) tag = 5;
        else if (up) tag = 6;
        const std::size_t at = base + static_cast<std::size_t>(day);
        field[F_WAVE_TAG][at] = static_cast<double>(tag);
        field[F_WAVE_UP][at] = up ? 1.0 : 0.0;
        field[F_WAVE_ENTRY][at] = tag == 4 ? 1.0 : 0.0;
        field[F_WAVE_EXIT][at] = (broken || fading) ? 1.0 : 0.0;
        field[F_WAVE_MA10][at] = ma10;
        field[F_WAVE_MA20][at] = ma20;
        field[F_WAVE_MA40][at] = ma40;
        field[F_WAVE_PEAK][at] = peak;
        field[F_WAVE_DEPTH][at] = depth;
        field[F_WAVE_CLOSE][at] = last;
    }
}

void evaluate_code_day(const Panel& panel, int code_index, int day, double* out) {
    const auto& field = panel.fields;
    const int days = panel.days;
    const std::size_t base = static_cast<std::size_t>(code_index) * static_cast<std::size_t>(days);
    const std::size_t cell = base + static_cast<std::size_t>(day);
    out[E_VALID] = 0.0;
    if (field[F_HAS][cell] <= 0.5 || field[F_BARS_COUNT][cell] < 80.0) return;
    const int prior = static_cast<int>(field[F_PREV_CELL][cell]);
    if (prior < 0 || static_cast<std::size_t>(prior) >= panel.total) return;
    const std::size_t prior_cell = static_cast<std::size_t>(prior);

    const double close = field[F_ADJ_CL][cell];
    const double previous_close = field[F_ADJ_CL][prior_cell];
    const double ma10 = field[F_MA10][cell];
    const double ma20 = field[F_MA20][cell];
    const double ma40 = field[F_MA40][cell];
    const double ma60 = field[F_MA60][cell];
    const double ma20_prior = field[F_MA20_PRIOR][cell];
    const double peak = field[F_PEAK][cell];
    const double pullback_depth = field[F_PULLBACK_DEPTH][cell];
    const bool touched = field[F_TOUCHED][cell] > 0.5;
    const double distance_ma20 = field[F_DISTANCE_MA20][cell];
    const double scale = field[F_SCALE][cell];
    const double trailing_stop_adj = field[F_TRAILING_STOP_ADJ][cell];
    const double raw_cci = field[F_CCI][cell];
    const double raw_prior_cci = field[F_CCI][prior_cell];
    const double current_cci = std::isfinite(raw_cci) ? raw_cci : 0.0;
    const double prior_cci = std::isfinite(raw_prior_cci) ? raw_prior_cci : current_cci;
    const double raw_hist = field[F_HIST][cell];
    const double raw_prior_hist = field[F_HIST][prior_cell];
    const double hist_now = std::isfinite(raw_hist) ? raw_hist : 0.0;
    const double hist_prior = std::isfinite(raw_prior_hist) ? raw_prior_hist : hist_now;
    const double dif_now = field[F_DIF][cell];
    const double dif_prior = field[F_DIF][prior_cell];
    const double dea_now = field[F_DEA][cell];
    const double dea_prior = field[F_DEA][prior_cell];
    const bool macd_up = hist_now > hist_prior;
    const bool macd_down = hist_now < hist_prior;
    const int macd_cross = dif_now > dea_now && dif_prior <= dea_prior ? 0
                         : dif_now < dea_now && dif_prior >= dea_prior ? 1
                         : dif_now > dea_now ? 2 : 3;
    const int cci_zone = current_cci >= 100.0 ? 0 : current_cci <= -100.0 ? 1
                       : current_cci <= 0.0 ? 2 : 3;
    const bool uptrend = ma10 > ma20 && ma20 > ma40 && ma20 > ma20_prior && close > ma20;
    const bool pullback_zone = 0.03 <= pullback_depth && pullback_depth <= 0.10
                            && touched && close <= peak * 0.98;
    const bool confirm = close > previous_close;
    const bool oversold = current_cci <= -100.0;
    const bool low_zone = current_cci <= 0.0;
    const bool buy_ready = uptrend && pullback_zone && ma10 <= close && close <= ma10 * 1.02
                        && confirm && macd_down && low_zone;
    const bool t_buyback = uptrend && pullback_zone && ma10 <= close && close <= ma10 * 1.03
                        && confirm && macd_down && current_cci <= -40.0;
    const bool overbought = current_cci >= 100.0;
    const bool t_sell = uptrend && macd_up && overbought;
    const bool strong_overheat = macd_up && current_cci >= 200.0;
    const double recent_high = field[F_RECENT_HIGH][cell];
    const bool fading = recent_high >= peak * 0.99 && close <= recent_high * 0.98 && close < previous_close;
    const bool stop_hit = close < trailing_stop_adj;
    const bool breakdown = close < ma20 || ma10 <= ma20 || fading;
    const bool broken = stop_hit || breakdown;
    const double average_turnover = field[F_AVG_TURNOVER][cell];
    const double amount_ok = average_turnover >= 100000000.0 ? 1.0 : 0.0;

    const double raw_close = field[F_CL][cell] / 100.0;
    const double raw_ma10 = ma10 * scale;
    const double raw_ma20 = ma20 * scale;
    const double raw_ma40 = ma40 * scale;
    const double raw_ma60 = ma60 * scale;
    const double raw_atr = field[F_ATR][cell] * scale;
    const double raw_peak = peak * scale;
    const double raw_high60 = field[F_HIGH60][cell] * scale;
    const double raw_low10 = field[F_RAW_LOW10][cell];
    const double raw_trailing_stop = std::max(
        0.01, py_round(field[F_RAW_TRAILING_STOP_UNROUNDED][cell], 2));
    const double raw_next_stop = std::max(
        0.01, py_round(field[F_RAW_NEXT_STOP_UNROUNDED][cell], 2));
    double buy_low = std::max(
        raw_next_stop * 1.005,
        std::min(raw_close, raw_ma10 * 0.988) - 0.10 * raw_atr);
    double buy_high = std::min(raw_close, raw_ma10 * 1.025);
    if (buy_high <= buy_low) {
        const double center = std::min(raw_close, raw_ma10);
        buy_low = center - 0.35 * raw_atr;
        buy_high = center + 0.25 * raw_atr;
    }
    buy_low = std::max(raw_next_stop * 1.005, buy_low);
    buy_high = std::max(buy_low + 0.01, buy_high);
    const double sell_low = std::max({
        raw_peak, raw_close + 0.70 * raw_atr, raw_close * 1.015
    });
    const double sell_high = sell_low + std::max(0.80 * raw_atr, raw_close * 0.01);

    out[E_VALID] = 1.0;
    out[E_OPEN] = field[F_OP][cell] / 100.0;
    out[E_CLOSE] = raw_close;
    out[E_MA10] = py_round(raw_ma10, 2);
    out[E_MA20] = py_round(raw_ma20, 2);
    out[E_MA40] = py_round(raw_ma40, 2);
    out[E_MA60] = py_round(raw_ma60, 2);
    out[E_MA20_SLOPE] = ma20 - ma20_prior;
    out[E_ATR] = py_round(raw_atr, 3);
    out[E_CCI] = py_round(current_cci, 2);
    out[E_CCI_PREV] = py_round(prior_cci, 2);
    out[E_DIF] = py_round(dif_now * scale, 4);
    out[E_DEA] = py_round(dea_now * scale, 4);
    out[E_HIST] = py_round(hist_now * scale, 4);
    out[E_HIST_PREV] = py_round(hist_prior * scale, 4);
    out[E_MACD_DIR] = macd_up ? 0.0 : macd_down ? 1.0 : 2.0;
    out[E_MACD_CROSS] = static_cast<double>(macd_cross);
    out[E_CCI_ZONE] = static_cast<double>(cci_zone);
    out[E_UPTREND] = uptrend ? 1.0 : 0.0;
    out[E_PULLBACK_DEPTH] = pullback_depth;
    out[E_DISTANCE_MA20] = distance_ma20;
    out[E_PULLBACK_ZONE] = pullback_zone ? 1.0 : 0.0;
    out[E_CONFIRM] = confirm ? 1.0 : 0.0;
    out[E_ABOVE_ENTRY_MA] = close >= ma10 ? 1.0 : 0.0;
    out[E_BELOW_ENTRY_CAP] = close <= ma10 * 1.02 ? 1.0 : 0.0;
    out[E_BUY_READY] = buy_ready ? 1.0 : 0.0;
    out[E_T_BUYBACK] = t_buyback ? 1.0 : 0.0;
    out[E_T_SELL] = t_sell ? 1.0 : 0.0;
    out[E_STRONG_OVERHEAT] = strong_overheat ? 1.0 : 0.0;
    out[E_OVERSOLD] = oversold ? 1.0 : 0.0;
    out[E_LOW_ZONE] = low_zone ? 1.0 : 0.0;
    out[E_OVERBOUGHT] = overbought ? 1.0 : 0.0;
    out[E_STOP_HIT] = stop_hit ? 1.0 : 0.0;
    out[E_BREAKDOWN] = breakdown ? 1.0 : 0.0;
    out[E_BROKEN] = broken ? 1.0 : 0.0;
    out[E_VOLUME_RATIO] = field[F_VOLUME_RATIO_5][cell];
    out[E_AVERAGE_TURNOVER] = average_turnover;
    out[E_STOP_DISTANCE] = field[F_STOP_DISTANCE][cell];
    out[E_REWARD_RISK] = field[F_REWARD_RISK][cell];
    out[E_TREND_STRENGTH] = field[F_TREND_STRENGTH][cell];
    out[E_HIGH20] = py_round(raw_peak, 2);
    out[E_HIGH60] = py_round(raw_high60, 2);
    out[E_LOW10] = py_round(raw_low10, 2);
    out[E_STOP] = raw_next_stop;
    out[E_TRAILING_STOP] = raw_trailing_stop;
    out[E_BUY_LOW] = py_round(buy_low, 2);
    out[E_BUY_HIGH] = py_round(buy_high, 2);
    out[E_SELL_LOW] = py_round(sell_low, 2);
    out[E_SELL_HIGH] = py_round(sell_high, 2);
    out[E_AMOUNT_OK] = amount_ok;
    out[E_DATA_BARS] = field[F_BARS_COUNT][cell];
}

bool build_panel(Panel& panel, const Calendar& calendar, const BarBlock* blocks) {
    static std::mutex compute_mutex;
    const std::lock_guard lock(compute_mutex);
    panel.threads = std::min(panel.codes, configured_threads());
    std::atomic<int> next{0};
    std::atomic<bool> failed{false};
    auto work = [&]() {
        try {
            while (!failed.load(std::memory_order_relaxed)) {
                const int code = next.fetch_add(1, std::memory_order_relaxed);
                if (code >= panel.codes) break;
                if (!decode_block(panel, code, calendar, blocks[code])) {
                    failed = true;
                    break;
                }
                compute_code(panel, code);
            }
        } catch (...) {
            failed = true;
        }
    };
    std::vector<std::jthread> threads;
    threads.reserve(panel.threads - 1);
    for (int index = 1; index < panel.threads; ++index) threads.emplace_back(work);
    work();
    for (auto& thread : threads) thread.join();
    return !failed.load();
}

void score_day(double* output, int* indices, int count) {
    auto row = [output](int index) { return output + static_cast<std::size_t>(index) * E_COUNT; };
    std::vector<int> ranked;
    ranked.reserve(count);
    for (int index = 0; index < count; ++index) {
        auto* item = row(indices[index]);
        if (item[E_UPTREND] && !item[E_BROKEN]) ranked.push_back(indices[index]);
    }
    if (ranked.size() < 5) ranked.assign(indices, indices + count);
    const int last = static_cast<int>(ranked.size()) - 1;
    const double denominator = std::max(1, last);
    auto rank = [&](EvalField field, EvalField result, bool descending) {
        std::sort(ranked.begin(), ranked.end(), [&](int left, int right) {
            const double first = row(left)[field];
            const double second = row(right)[field];
            if (first == second) return descending ? left > right : left < right;
            return descending ? first > second : first < second;
        });
        for (int position = 0; position <= last; ++position) {
            row(ranked[position])[result] = (last - position) / denominator;
        }
    };
    rank(E_TREND_STRENGTH, E_TREND_RANK, true);
    rank(E_REWARD_RISK, E_REWARD_RANK, true);
    rank(E_CCI, E_OVERSOLD_RANK, false);
    rank(E_VOLUME_RATIO, E_VOLUME_RANK, false);
    for (const int index : ranked) {
        auto* item = row(index);
        item[E_RANKED] = 1.0;
        item[E_SCORE] = (item[E_TREND_RANK] + item[E_REWARD_RANK] +
                         item[E_OVERSOLD_RANK] + item[E_VOLUME_RANK]) / 4.0;
    }
    std::sort(indices, indices + count, [&](int left, int right) {
        const double first = row(left)[E_SCORE];
        const double second = row(right)[E_SCORE];
        return first == second ? left < right : first > second;
    });
}

void rank_factors(const Panel& panel, int day, int* indices, int count, FactorScore* scores) {
    auto rank = [&](Field field, double FactorScore::*member, bool descending) {
        const auto& values = panel.fields[field];
        auto value = [&](int code) { return values[code * panel.days + day]; };
        std::sort(indices, indices + count, [&](int left, int right) {
            return descending ? value(left) > value(right) : value(left) < value(right);
        });
        int first = 0;
        while (first < count) {
            int stop = first + 1;
            while (stop < count && value(indices[first]) == value(indices[stop])) ++stop;
            const double percentile = (first + stop - 1) / (2.0 * (count - 1));
            for (int position = first; position < stop; ++position) {
                scores[indices[position]].*member = percentile;
            }
            first = stop;
        }
    };
    rank(F_MOMENTUM, &FactorScore::momentum, false);
    rank(F_VOLATILITY, &FactorScore::volatility, true);
    rank(F_VOLUME_RATIO, &FactorScore::volume, false);
    for (int position = 0; position < count; ++position) {
        auto& item = scores[indices[position]];
        item.score = (item.momentum + item.volatility + item.volume) / 3.0;
    }
    std::sort(indices, indices + count, [&](int left, int right) {
        if (scores[left].score == scores[right].score) return left < right;
        return scores[left].score > scores[right].score;
    });
}

Valuation valuation(const FinancialHistory& history, int day, int first, double price) {
    Valuation result{};
    const int cutoff = day - (day % 10000 == 229 ? 10001 : 10000);
    double factor = 1.0;
    double cash = 0.0;
    for (const auto* event : history.distributions) {
        if (event->visible <= cutoff || event->visible > day) continue;
        factor *= 1.0 + event->bonus;
        cash += event->value / factor;
    }
    result.yield_rate = cutoff >= first && price > 0.0
                      ? cash / price : std::numeric_limits<double>::quiet_NaN();
    const FinancialEvent* equity = nullptr;
    for (auto entry = history.equity.rbegin(); entry != history.equity.rend(); ++entry) {
        if ((*entry)->visible <= day) {
            equity = *entry;
            result.equity = equity->period;
            break;
        }
    }
    const FinancialEvent* latest = nullptr;
    for (const auto* report : history.profits) {
        if (report->visible <= day && report->period >= result.period) {
            latest = report;
            result.period = report->period;
        }
    }
    if (!equity || !latest || day > latest->expiry || price <= 0.0 || std::isnan(latest->value)) return result;
    double profit = latest->value;
    int usable = std::max(equity->visible, latest->visible);
    if (latest->period % 10000 != 1231) {
        const int prior_period = latest->period - 10000;
        const int prior_year = prior_period / 10000 * 10000 + 1231;
        const FinancialEvent* annual = nullptr;
        const FinancialEvent* prior = nullptr;
        for (const auto* report : history.profits) {
            if (report->visible > day) continue;
            if (report->period == prior_year) annual = report;
            if (report->period == prior_period) prior = report;
        }
        if (!annual || !prior || std::isnan(annual->value) || std::isnan(prior->value)) return result;
        profit = profit + annual->value - prior->value;
        usable = std::max({usable, annual->visible, prior->visible});
    }
    result.usable = usable;
    if (profit > 0.0 && std::isfinite(profit)) result.pe = price * equity->value / profit;
    return result;
}

}

extern "C" {

__declspec(dllexport) int qp_layout(int fields, int evaluation, int block_size, int adjustment_size,
                                    int event_size, int value_size, int quantity_size) {
    return fields == F_COUNT && evaluation == E_COUNT && block_size == sizeof(BarBlock)
        && adjustment_size == sizeof(Adjustment) && event_size == sizeof(FinancialEvent)
        && value_size == sizeof(Valuation) && quantity_size == sizeof(std::int64_t);
}

__declspec(dllexport) void* qp_load(
    int codes, int days, const char* dates, const BarBlock* blocks,
    const Adjustment* adjustments, int adjustment_count) {
    if (codes <= 0 || days <= 0 || !dates || !blocks || adjustment_count < 0 ||
        (adjustment_count && !adjustments) || codes > std::numeric_limits<int>::max() / days ||
        codes > std::numeric_limits<int>::max() / E_COUNT) {
        return nullptr;
    }
    try {
        Calendar calendar;
        calendar.reserve(days);
        for (int day = 0; day < days; ++day) {
            calendar.emplace(std::string_view(dates + static_cast<std::size_t>(day) * 10, 10), day);
        }
        auto panel = std::make_unique<Panel>();
        panel->codes = codes;
        panel->days = days;
        panel->total = static_cast<std::size_t>(codes) * static_cast<std::size_t>(days);
        panel->fields.resize(F_COUNT);
        for (auto& field : panel->fields) field.resize(panel->total);
        for (int index = 0; index < adjustment_count; ++index) {
            const auto& event = adjustments[index];
            if (event.cell < 0 || static_cast<std::size_t>(event.cell) >= panel->total ||
                !std::isfinite(event.dividend) || !std::isfinite(event.bonus)) return nullptr;
            panel->fields[F_DIV][event.cell] = event.dividend;
            panel->fields[F_BONUS][event.cell] = event.bonus;
        }
        if (!build_panel(*panel, calendar, blocks)) return nullptr;
        return panel.release();
    } catch (...) {
        return nullptr;
    }
}

__declspec(dllexport) int qp_rank_day(double* output, int capacity, int* indices, int count) {
    if (!output || !indices || count < 0 || capacity < count) return -1;
    try {
        int valid = 0;
        for (int position = 0; position < count; ++position) {
            const int index = indices[position];
            if (index < 0 || index >= capacity) return -1;
            auto* item = output + static_cast<std::size_t>(index) * E_COUNT;
            if (!item[E_VALID] || !item[E_AMOUNT_OK]) continue;
            std::fill(item + E_RANKED, item + E_COUNT, 0.0);
            indices[valid++] = index;
        }
        if (valid) score_day(output, indices, valid);
        return valid;
    } catch (...) {
        return -1;
    }
}

__declspec(dllexport) int qp_factors(void* handle, int day, int* indices, int count, FactorScore* scores) {
    if (!handle || !indices || !scores || count < 0 || day < 0) return -1;
    const auto& panel = *static_cast<Panel*>(handle);
    if (day >= panel.days || count > panel.codes) return -1;
    int valid = 0;
    for (int position = 0; position < count; ++position) {
        const int code = indices[position];
        if (code < 0 || code >= panel.codes) return -1;
        if (panel.fields[F_FACTOR_VALID][code * panel.days + day]) indices[valid++] = code;
    }
    if (valid >= 5) rank_factors(panel, day, indices, valid, scores);
    return valid;
}

__declspec(dllexport) int qp_valuations(void* handle, const int* dates, int first,
                                       const FinancialEvent* events, int count, Valuation* output) {
    if (!handle || !dates || !events || count < 0 || !output) return 0;
    const auto& panel = *static_cast<Panel*>(handle);
    try {
        std::vector<FinancialHistory> history(panel.codes);
        for (int index = 0; index < count; ++index) {
            const auto& event = events[index];
            if (event.code < 0 || event.code >= panel.codes) return 0;
            auto& items = history[event.code];
            switch (event.kind) {
                case EQUITY: items.equity.push_back(&event); break;
                case PROFIT: items.profits.push_back(&event); break;
                case DISTRIBUTION: items.distributions.push_back(&event); break;
                default: return 0;
            }
        }
        for (int code = 0; code < panel.codes; ++code) {
            for (int offset = 0; offset < panel.days; ++offset) {
                const int cell = code * panel.days + offset;
                if (!panel.fields[F_HAS][cell]) continue;
                const double price = panel.fields[F_CL][cell] / 100.0;
                output[cell] = valuation(history[code], dates[offset], first, price);
            }
        }
        return 1;
    } catch (...) {
        return 0;
    }
}

__declspec(dllexport) const double* qp_field(void* handle, int field) {
    if (!handle || field < 0 || field >= F_COUNT) return nullptr;
    auto* panel = static_cast<Panel*>(handle);
    return panel->fields[field].data();
}

__declspec(dllexport) int qp_total(void* handle) {
    if (!handle) return 0;
    return static_cast<int>(static_cast<Panel*>(handle)->total);
}

__declspec(dllexport) int qp_codes(void* handle) {
    if (!handle) return 0;
    return static_cast<Panel*>(handle)->codes;
}

__declspec(dllexport) int qp_days(void* handle) {
    if (!handle) return 0;
    return static_cast<Panel*>(handle)->days;
}

__declspec(dllexport) int qp_threads(void* handle) {
    if (!handle) return 0;
    return static_cast<Panel*>(handle)->threads;
}

__declspec(dllexport) int qp_eval_day(void* handle, int day, double* output, int capacity) {
    if (!handle || !output || day < 0) return 0;
    auto* panel = static_cast<Panel*>(handle);
    if (day >= panel->days || capacity < panel->codes * E_COUNT) return 0;
    try {
        for (int code = 0; code < panel->codes; ++code) {
            evaluate_code_day(*panel, code, day, output + static_cast<std::size_t>(code) * E_COUNT);
        }
        return panel->codes;
    } catch (...) {
        return 0;
    }
}

__declspec(dllexport) void qp_destroy(void* handle) {
    delete static_cast<Panel*>(handle);
}

__declspec(dllexport) int qp_position_plans(
    double capital, int count,
    const double* closes, const double* stops, const int* lots,
    std::int64_t* base_qty, std::int64_t* t_qty) {
    if (count < 0) return 0;
    if (count == 0) return 1;
    if (!std::isfinite(capital) || capital <= 0.0 || capital > 9007199254740991.0 ||
        !closes || !stops || !lots || !base_qty || !t_qty) {
        return 0;
    }
    for (int index = 0; index < count; ++index) {
        const int lot = lots[index];
        if (lot <= 0) {
            base_qty[index] = 0;
            t_qty[index] = 0;
            continue;
        }
        const double price_cents = std::nearbyint(closes[index] * 100.0);
        const double stop_cents = std::nearbyint(stops[index] * 100.0);
        if (!std::isfinite(price_cents) || !std::isfinite(stop_cents)) return 0;
        const double risk_distance = price_cents
            ? std::max(0.005, (price_cents - stop_cents) / price_cents)
            : 0.01;
        std::int64_t qty = 0;
        if (price_cents > 0) {
            const double unit = price_cents * lot;
            const double budget = std::min(capital * 0.20, capital * 0.01 / risk_distance);
            const double whole_lots = (budget - std::fmod(budget, unit)) / unit;
            qty = static_cast<std::int64_t>(std::nearbyint(whole_lots)) * lot;
        }
        base_qty[index] = qty;
        t_qty[index] = qty < 3 * lot ? 0 : ((qty / 3) / lot) * lot;
    }
    return 1;
}

}
