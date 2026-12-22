#include <charconv>
#include <cmath>
#include <cstddef>
#include <cstring>
#include <system_error>

namespace {
struct Reader {
    const char* cursor;
    const char* end;

    bool take(char value) {
        if (cursor == end || *cursor != value) return false;
        ++cursor;
        return true;
    }

    bool number(double& value) {
        bool quoted = take('"');
        auto parsed = std::from_chars(cursor, end, value, std::chars_format::general);
        if (parsed.ec != std::errc{} || !std::isfinite(value) || value < 0) return false;
        cursor = parsed.ptr;
        return !quoted || take('"');
    }

    bool code(char* output) {
        if (!take('"') || end-cursor < 7) return false;
        for (int index = 0; index < 6; ++index) {
            if (cursor[index] < '0' || cursor[index] > '9') return false;
        }
        std::memcpy(output, cursor, 6);
        cursor += 6;
        output[6] = '\n';
        return take('"');
    }
};
}

extern "C" __declspec(dllexport) int swing_unpack_v1(const char* data, std::size_t size, char* codes,
                                                     double* matrix, int capacity) noexcept {
    if (!data || !codes || !matrix || !size || size > 67108864 || capacity <= 0 || capacity > 100000) return -1;
    Reader reader{data, data+size};
    if (!reader.take('[')) return -1;
    int count = 0;
    if (!reader.take(']')) {
        do {
            if (count >= capacity || !reader.take('[') || !reader.code(codes+count*7)) return -1;
            double* row = matrix+count*11;
            for (int column : {0, 1, 2, 7, 8, 9, 10}) {
                if (!reader.take(',') || !reader.number(row[column])) return -1;
            }
            if (!reader.take(']') || row[8]<=0 || row[0]<row[8] || row[0]>row[7] || row[9]<row[8]
                || row[9]>row[7] || row[10]<=0) return -1;
            row[3] = (row[7]+row[8]+row[0])*row[10]/3.0;
            row[4] = row[5] = row[6] = 0.;
            ++count;
        } while (reader.take(','));
        if (!reader.take(']')) return -1;
    }
    return reader.cursor == reader.end ? count : -1;
}
