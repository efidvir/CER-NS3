/* mw-unified.cc -- unified microwave-network simulator (component A of unified_sim).
 *
 * One ns-3 program, two fidelities, one canonical output bundle.
 *
 *   --fidelity=low   1-s analytic RF/G.826/ACM/alarm/reachability state + fluid max-min traffic
 *   --fidelity=high  the same 1-s RF/state model + ns-3 point-to-point devices carrying real UDP
 *                    packets (rate = ACM capacity / rateScale), a per-receive-device ErrorModel driven
 *                    by the instantaneous RF state, routes recomputed on every state change, Ethernet
 *                    counters from device byte counters.
 *
 * Inputs : --topo (both link schemas + linked_ids), --calib (every key optional, documented fallbacks
 *          recorded in manifest.json), --faults (scenario spec, see "Scenario registry and parser").
 * Outputs: manifest.json nodes.csv links.csv pm_radio.csv pm_eth.csv events.csv reach.csv truth.json
 *          [debug_1s/] [orig_state/ with --emitOrigState=1] in --outDir.
 *
 * Scenarios: docs/SCENARIOS.md.
 * Do NOT include ns3/mtp-interface.h (the ns-3 build of this package has no mtp module).
 */
#include "ns3/applications-module.h"
#include "ns3/core-module.h"
#include "ns3/internet-module.h"
#include "ns3/network-module.h"
#include "ns3/point-to-point-module.h"
#include "ns3/traffic-control-module.h" // [TF] 9.2: default FqCoDel root queue removed

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <deque>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <queue>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/stat.h>
#include <unordered_map>
#include <vector>

// [REALISM-SWITCH] realism v2: one switch per realism step.
// --realismSkip=2.4,6.3 turns the listed steps off; --legacy=1 turns every step off.
// New behaviour of a step is coded as: if (RealismOn("2.4")) { ... }
static std::set<std::string> g_realismSkip;
static bool g_realismLegacy = false;
// [INT] compiled-in default skip set (comma-separated step ids, empty = every step on), used when --realismSkip is not
// given; a release binary carries a gate-adopted skip set here without a wrapper (--realismSkip=none turns every step on).
// [fix] 7.4 (idle sites) and 7.6 (frozen counters, standing outages) are off by default: their class draws
// exempt every fault target, its subtree and core path for the whole run, so in a faulted case the fault footprint is
// the only busy, non-frozen part of the network (ground truth visible in pm_eth from t=0).
// Turn them on with --realismSkip=none once the draws are fault-independent and make_cases picks traffic targets.
static const char* kRealismDefaultSkip = "7.4,7.6";
static bool RealismOn(const char* step)
{
    return !g_realismLegacy && g_realismSkip.count(step) == 0;
}

namespace mwu
{

static const char* kVersion = "mw-unified 1.0 (2026-10-22)";

// ------------------------------------------------------------------------------------------
// small helpers
// ------------------------------------------------------------------------------------------
[[noreturn]] static void Die(const std::string& msg)
{
    std::cerr << "[mw-unified] ERROR: " << msg << std::endl;
    std::exit(2);
}

static void Warn(const std::string& msg)
{
    std::cerr << "[mw-unified] WARN: " << msg << std::endl;
}

static std::string Trim(const std::string& s)
{
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos)
    {
        return "";
    }
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}

static std::vector<std::string> Split(const std::string& s, char sep)
{
    std::vector<std::string> out;
    std::string cur;
    for (char c : s)
    {
        if (c == sep)
        {
            out.push_back(cur);
            cur.clear();
        }
        else
        {
            cur.push_back(c);
        }
    }
    out.push_back(cur);
    return out;
}

static std::string JsonEsc(const std::string& s)
{
    std::string o;
    for (unsigned char c : s)
    {
        switch (c)
        {
        case '"': o += "\\\""; break;
        case '\\': o += "\\\\"; break;
        case '\n': o += "\\n"; break;
        case '\r': o += "\\r"; break;
        case '\t': o += "\\t"; break;
        default:
            if (c < 0x20)
            {
                char buf[8];
                std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                o += buf;
            }
            else
            {
                o.push_back(static_cast<char>(c));
            }
        }
    }
    return o;
}

static std::string CsvEsc(const std::string& s)
{
    if (s.find_first_of(",\"\n") == std::string::npos)
    {
        return s;
    }
    std::string o = "\"";
    for (char c : s)
    {
        if (c == '"')
        {
            o += "\"\"";
        }
        else
        {
            o.push_back(c);
        }
    }
    return o + "\"";
}

static std::string Fmt(double v, int prec)
{
    if (!std::isfinite(v))
    {
        return "";
    }
    std::ostringstream os;
    os << std::fixed << std::setprecision(prec) << v;
    std::string s = os.str();
    if (s == "-0" || s == "-0.0" || s == "-0.00" || s == "-0.000")
    {
        s = s.substr(1);
    }
    return s;
}

static bool MkDir(const std::string& p)
{
    struct stat st;
    if (stat(p.c_str(), &st) == 0)
    {
        return true;
    }
    std::string cur;
    for (size_t i = 0; i < p.size(); ++i)
    {
        cur.push_back(p[i]);
        if (p[i] == '/' || i + 1 == p.size())
        {
            if (stat(cur.c_str(), &st) != 0)
            {
                mkdir(cur.c_str(), 0755);
            }
        }
    }
    return stat(p.c_str(), &st) == 0;
}

static constexpr double kPi = 3.14159265358979323846;

static double HaversineKm(double lat1, double lon1, double lat2, double lon2)
{
    const double r = 6371.0;
    double p1 = lat1 * kPi / 180, p2 = lat2 * kPi / 180;
    double dp = (lat2 - lat1) * kPi / 180, dl = (lon2 - lon1) * kPi / 180;
    double a = std::sin(dp / 2) * std::sin(dp / 2) + std::cos(p1) * std::cos(p2) * std::sin(dl / 2) * std::sin(dl / 2);
    return 2 * r * std::atan2(std::sqrt(a), std::sqrt(std::max(0.0, 1 - a)));
}

// ------------------------------------------------------------------------------------------
// minimal JSON (recursive descent; enough for topology / calibration / alarm catalog files)
// ------------------------------------------------------------------------------------------
struct JVal
{
    enum Type
    {
        NUL,
        BOOL,
        NUM,
        STR,
        ARR,
        OBJ
    };

    Type t = NUL;
    bool b = false;
    double n = 0;
    std::string s;
    std::vector<JVal> a;
    std::vector<std::pair<std::string, JVal>> o;

    const JVal* Get(const std::string& k) const
    {
        if (t != OBJ)
        {
            return nullptr;
        }
        for (const auto& kv : o)
        {
            if (kv.first == k)
            {
                return &kv.second;
            }
        }
        return nullptr;
    }

    bool IsNum() const
    {
        if (t == NUM)
        {
            return true;
        }
        if (t == STR)
        {
            char* e = nullptr;
            std::strtod(s.c_str(), &e);
            return e && *e == 0 && !s.empty();
        }
        return false;
    }

    double Num(double d = 0) const
    {
        if (t == NUM)
        {
            return n;
        }
        if (t == BOOL)
        {
            return b ? 1 : 0;
        }
        if (t == STR)
        {
            char* e = nullptr;
            double v = std::strtod(s.c_str(), &e);
            if (e && *e == 0 && !s.empty())
            {
                return v;
            }
        }
        return d;
    }

    std::string Str(const std::string& d = "") const
    {
        if (t == STR)
        {
            return s;
        }
        if (t == NUM)
        {
            std::ostringstream os;
            if (std::fabs(n - std::round(n)) < 1e-9 && std::fabs(n) < 1e15)
            {
                os << static_cast<long long>(std::llround(n));
            }
            else
            {
                os << n;
            }
            return os.str();
        }
        if (t == BOOL)
        {
            return b ? "true" : "false";
        }
        return d;
    }

    bool Bool(bool d = false) const
    {
        if (t == BOOL)
        {
            return b;
        }
        if (t == NUM)
        {
            return n != 0;
        }
        if (t == STR)
        {
            return s == "true" || s == "1" || s == "yes" || s == "True";
        }
        return d;
    }
};

class JParser
{
  public:
    explicit JParser(const std::string& txt)
        : m_s(txt)
    {
    }

    JVal Parse()
    {
        Ws();
        JVal v = Value();
        Ws();
        if (m_i != m_s.size())
        {
            Err("trailing characters");
        }
        return v;
    }

  private:
    const std::string& m_s;
    size_t m_i = 0;

    [[noreturn]] void Err(const std::string& m)
    {
        Die("JSON parse error at offset " + std::to_string(m_i) + ": " + m);
    }

    void Ws()
    {
        while (m_i < m_s.size() && (m_s[m_i] == ' ' || m_s[m_i] == '\t' || m_s[m_i] == '\n' || m_s[m_i] == '\r'))
        {
            ++m_i;
        }
    }

    JVal Value()
    {
        if (m_i >= m_s.size())
        {
            Err("unexpected end");
        }
        char c = m_s[m_i];
        if (c == '{')
        {
            return Object();
        }
        if (c == '[')
        {
            return Array();
        }
        if (c == '"')
        {
            JVal v;
            v.t = JVal::STR;
            v.s = String();
            return v;
        }
        if (m_s.compare(m_i, 4, "true") == 0)
        {
            m_i += 4;
            JVal v;
            v.t = JVal::BOOL;
            v.b = true;
            return v;
        }
        if (m_s.compare(m_i, 5, "false") == 0)
        {
            m_i += 5;
            JVal v;
            v.t = JVal::BOOL;
            return v;
        }
        if (m_s.compare(m_i, 4, "null") == 0)
        {
            m_i += 4;
            return JVal();
        }
        if (m_s.compare(m_i, 3, "NaN") == 0)
        {
            m_i += 3;
            return JVal();
        }
        return Number();
    }

    JVal Number()
    {
        size_t st = m_i;
        if (m_i < m_s.size() && (m_s[m_i] == '-' || m_s[m_i] == '+'))
        {
            ++m_i;
        }
        if (m_s.compare(m_i, 8, "Infinity") == 0)
        {
            m_i += 8;
            JVal v;
            v.t = JVal::NUM;
            v.n = (m_s[st] == '-') ? -1e308 : 1e308;
            return v;
        }
        while (m_i < m_s.size() && (std::isdigit(static_cast<unsigned char>(m_s[m_i])) || m_s[m_i] == '.' ||
                                    m_s[m_i] == 'e' || m_s[m_i] == 'E' || m_s[m_i] == '-' || m_s[m_i] == '+'))
        {
            ++m_i;
        }
        if (st == m_i)
        {
            Err("bad value");
        }
        JVal v;
        v.t = JVal::NUM;
        v.n = std::strtod(m_s.substr(st, m_i - st).c_str(), nullptr);
        return v;
    }

    static void PutUtf8(std::string& o, uint32_t cp)
    {
        if (cp < 0x80)
        {
            o.push_back(static_cast<char>(cp));
        }
        else if (cp < 0x800)
        {
            o.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            o.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
        else if (cp < 0x10000)
        {
            o.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            o.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            o.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
        else
        {
            o.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            o.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            o.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            o.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    std::string String()
    {
        ++m_i; // opening quote
        std::string o;
        while (m_i < m_s.size())
        {
            char c = m_s[m_i++];
            if (c == '"')
            {
                return o;
            }
            if (c == '\\')
            {
                if (m_i >= m_s.size())
                {
                    Err("bad escape");
                }
                char e = m_s[m_i++];
                switch (e)
                {
                case 'n': o.push_back('\n'); break;
                case 't': o.push_back('\t'); break;
                case 'r': o.push_back('\r'); break;
                case 'b': o.push_back('\b'); break;
                case 'f': o.push_back('\f'); break;
                case 'u': {
                    uint32_t cp = std::stoul(m_s.substr(m_i, 4), nullptr, 16);
                    m_i += 4;
                    if (cp >= 0xD800 && cp <= 0xDBFF && m_s.compare(m_i, 2, "\\u") == 0)
                    {
                        uint32_t lo = std::stoul(m_s.substr(m_i + 2, 4), nullptr, 16);
                        m_i += 6;
                        cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    }
                    PutUtf8(o, cp);
                    break;
                }
                default: o.push_back(e);
                }
            }
            else
            {
                o.push_back(c);
            }
        }
        Err("unterminated string");
    }

    JVal Array()
    {
        ++m_i;
        JVal v;
        v.t = JVal::ARR;
        Ws();
        if (m_i < m_s.size() && m_s[m_i] == ']')
        {
            ++m_i;
            return v;
        }
        while (true)
        {
            Ws();
            v.a.push_back(Value());
            Ws();
            if (m_i >= m_s.size())
            {
                Err("unterminated array");
            }
            if (m_s[m_i] == ',')
            {
                ++m_i;
                continue;
            }
            if (m_s[m_i] == ']')
            {
                ++m_i;
                return v;
            }
            Err("expected , or ]");
        }
    }

    JVal Object()
    {
        ++m_i;
        JVal v;
        v.t = JVal::OBJ;
        Ws();
        if (m_i < m_s.size() && m_s[m_i] == '}')
        {
            ++m_i;
            return v;
        }
        while (true)
        {
            Ws();
            if (m_i >= m_s.size() || m_s[m_i] != '"')
            {
                Err("expected key");
            }
            std::string k = String();
            Ws();
            if (m_i >= m_s.size() || m_s[m_i] != ':')
            {
                Err("expected :");
            }
            ++m_i;
            Ws();
            v.o.emplace_back(k, Value());
            Ws();
            if (m_i >= m_s.size())
            {
                Err("unterminated object");
            }
            if (m_s[m_i] == ',')
            {
                ++m_i;
                continue;
            }
            if (m_s[m_i] == '}')
            {
                ++m_i;
                return v;
            }
            Err("expected , or }");
        }
    }
};

static JVal LoadJsonFile(const std::string& path)
{
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs)
    {
        Die("cannot open " + path);
    }
    std::string txt((std::istreambuf_iterator<char>(ifs)), std::istreambuf_iterator<char>());
    if (txt.size() >= 3 && static_cast<unsigned char>(txt[0]) == 0xEF)
    {
        txt = txt.substr(3); // UTF-8 BOM
    }
    JParser p(txt);
    return p.Parse();
}

[[maybe_unused]] static const JVal* JPath(const JVal* v, std::initializer_list<const char*> keys)
{
    for (const char* k : keys)
    {
        if (!v)
        {
            return nullptr;
        }
        v = v->Get(k);
    }
    return v;
}

// ------------------------------------------------------------------------------------------
// random numbers: one independent xoshiro256** stream per entity (common random numbers:
// draw counts per entity per second are fixed, so faults on one entity never shift others)
// ------------------------------------------------------------------------------------------
static uint64_t SplitMix(uint64_t& x)
{
    uint64_t z = (x += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static uint64_t HashSeed(uint64_t seed, uint64_t kind, uint64_t a = 0, uint64_t b = 0, uint64_t c = 0)
{
    uint64_t x = seed * 0x100000001B3ULL + 0xCBF29CE484222325ULL;
    uint64_t h = SplitMix(x);
    x ^= kind * 0x9E3779B97F4A7C15ULL;
    h ^= SplitMix(x);
    x ^= (a + 1) * 0xC2B2AE3D27D4EB4FULL;
    h ^= SplitMix(x);
    x ^= (b + 7) * 0x165667B19E3779F9ULL;
    h ^= SplitMix(x);
    x ^= (c + 13) * 0x27D4EB2F165667C5ULL;
    h ^= SplitMix(x);
    return h;
}

struct Rng
{
    uint64_t s[4];

    explicit Rng(uint64_t seed = 1)
    {
        uint64_t z = seed;
        for (auto& v : s)
        {
            v = SplitMix(z);
        }
    }

    static uint64_t Rotl(uint64_t x, int k)
    {
        return (x << k) | (x >> (64 - k));
    }

    uint64_t Next()
    {
        uint64_t r = Rotl(s[1] * 5, 7) * 9;
        uint64_t t = s[1] << 17;
        s[2] ^= s[0];
        s[3] ^= s[1];
        s[1] ^= s[2];
        s[0] ^= s[3];
        s[2] ^= t;
        s[3] = Rotl(s[3], 45);
        return r;
    }

    double U()
    {
        return static_cast<double>(Next() >> 11) * (1.0 / 9007199254740992.0);
    }

    double UOpen()
    {
        double x;
        do
        {
            x = U();
        } while (x <= 0.0);
        return x;
    }

    double Normal()
    {
        double u1 = UOpen(), u2 = U();
        return std::sqrt(-2.0 * std::log(u1)) * std::cos(2 * kPi * u2);
    }

    double Expo(double mean)
    {
        return -mean * std::log(UOpen());
    }

    int Poisson(double lam)
    {
        if (lam <= 0)
        {
            return 0;
        }
        if (lam > 50)
        {
            return std::max(0, static_cast<int>(std::lround(lam + std::sqrt(lam) * Normal())));
        }
        double L = std::exp(-lam), p = 1.0;
        int k = 0;
        do
        {
            ++k;
            p *= U();
        } while (p > L);
        return k - 1;
    }
};

enum RngKind : uint64_t
{
    RK_LINKATTR = 1,
    RK_CD_WANDER,
    RK_CD_BURST,
    RK_LINK_FADE,
    RK_NE_GAP,
    RK_NE_POLL,
    RK_SITE_DEMAND,
    RK_FAULT,
    RK_NETGAP,
    RK_BG_ALARM,
    RK_BG_CHRONIC,
    RK_PACKET,
    RK_SITE_SHAPE,  // P-1 rework: per-site daily-shape exponent and slow demand noise
    RK_VPN,         // P-1 rework: VPN endpoint selection
    RK_FADE_MARGIN, // P-1 rework: per-link fade margin draw
    // realism v1, appended so that every existing stream keeps its value
    RK_BG_STATE,   // 0.7a: STATE and duration of one background nuisance alarm (own stream per event)
    RK_BG_SITE,    // 0.7c: extra NE-scope events of a multi-link site and the link end of each event
    RK_SCHED,      // 0.7b: scheduled-op cycle activity and the draws of a site's further link ends
    RK_SCHED_STATE, // 0.7b: STATE and duration of one scheduled-op raise
    RK_RSL_OOR,     // 0.1: per carrier-direction RX-level (1727) threshold draw
    RK_DEVICE,      // Phase 1: per-link device and joint attribute draw
    RK_BG_DEV,      // Phase 1 5.3: device-scoped thinning / extra events / end choice of background keys
    RK_CFG_SEQ,     // Phase 1 5.4: config backup sequence steps
    RK_HOLD_COMP,   // Phase 1 5.6: holdover companions
    RK_INCOMPLETE,  // Phase 1 7.2: INCOMPLETE_INTEGRITY persistence (hash only)
    // [TA] realism v2 track TA (radio structure), explicit values 1100-1199 so that no stream ever shifts
    RK_TA_LINK_WANDER = 1100, // 2.1: link-shared slow wander, one draw per link per second
    RK_TA_WANDER_PAR = 1101,  // 2.7: per-link clear-air sigma and tau draw
    RK_TA_ASYM = 1102,        // 2.4: per carrier-direction background-fade depth offset
    RK_TA_CARRIER = 1103,     // 6.3: per-carrier partial independence of background fades (multi-carrier links)
    RK_TA_RCF = 1104,         // 6.3: per-episode remote comm failure gate of background no-frame episodes
    RK_TA_ONESIDED = 1105,     // 2.9: one-sided persistent degradation class and its episodes
    // [TB] track TB (radio PM statistics), explicit values 1200-1299
    RK_TB_SCINT = 1200,      // 2.2: per carrier-direction scintillation noise (one Normal per second, always drawn)
    RK_TB_SCINT_LINK = 1201, // 2.2: per-link clear-air scintillation level (drawn once)
    RK_TB_NOISE_LINK = 1202, // 2.6: per carrier-direction MSE / XPI noise level (drawn once)
    RK_TB_UAS = 1203,        // 2.8u: UAS-versus-depth SES runs (one U per second, always drawn)
    RK_TB_STUCK = 1204,       // 3.4: threshold-counter population (drawn once)
    // [TC] realism v2 track TC (explicit values 1300-1399)
    RK_TC_ACM = 1300,  // 3.1: configured ACM mode per link
    RK_TC_ATPC = 1301, // 3.2: ATPC enabled per link
    RK_TC_FADE = 1302, // 2.5/2.10: per-link background fades (rate rank, count, start, duration, depth)
    RK_TC_CELL = 1303,  // 2.5: clustered fade cells (space and time)
    // [TD] realism v2 track TD (1400-1499): 1.1 LOST CONTACT, 5.1 spontaneous, 5.2 chronic, 5.5 companions
    RK_TD_LCDET = 1400,      // 1.1 detection delay per root outage
    RK_TD_LCCLR = 1401,      // 1.1 clear sweep jitter / early clear
    RK_TD_SPONT = 1402,      // 5.1 spontaneous background events per link end and key
    RK_TD_CHRONIC = 1403,    // 5.2 chronic class (drawn without the run seed: a property of the network)
    RK_TD_CHRONIC_EV = 1404, // 5.2 events of a chronic emitter
    RK_TD_COMP = 1405,        // 5.5 companions and nuisance thinning (hash only)
    // [TE] realism v2 track TE (range 1500-1599)
    RK_TE_PWR = 1500,   // 6.4 background power cycles (count, start, off length per NE)
    RK_TE_UVBG = 1501,  // 6.5 background power_under_voltage (32000)
    RK_TE_HOLD = 1502,  // 6.5 battery hold time (hash only)
    RK_TE_P17 = 1503,   // 6.6 R-17 mode=mix draw (hash only)
    RK_TE_ETHIF = 1504, // 6.7 Ethernet interface down/up with Loss of Carrier (hash only)
    RK_TE_PSW = 1505,    // 6.8 per-end switchover offset (hash only)
    // [TF] track TF (7.4 7.5 7.6), explicit values from the TF range 1600-1699
    RK_TF_LEVEL = 1600, // 7.4: idle-site class and per-site traffic level
    RK_TF_PEAK = 1601,  // 7.5: low-fidelity peak/mean draws (hash per port and bin)
    RK_TF_ART = 1602,   // 7.6: artefact classes (hash per port / carrier-end)
    // [TG] realism v2 track TG (explicit values 1700-1799)
    RK_TG_ADJ = 1700,  // 6.1: dead interval and hold of one routing adjacency outage (own stream per outage)
    RK_TG_FLAP = 1701, // 2.3: background flap draws (one stream per link and part)
    RK_TG_VPN = 1702,  // C2: VPN selection of a PE service loss (hash only)
    // [TH] realism v2 track TH (explicit values 1800-1899)
    RK_TH_TDM = 1800, // [TH] C3: P-28 TDM circuit fault draws (mode, fan-out, lags, hits)
    RK_TH_ACM = 1801, // [TH] C4: P-29 ACM storm excursions
    RK_TH_ACM_BG = 1802 // [TH] C4b: chronic ACM-storm background (links, episodes, excursions)
};

// FNV-1a of a key string (realism v1: per-key stream seeds that do not depend on map order)
static uint64_t StrHash(const std::string& s)
{
    uint64_t h = 1469598103934665603ULL;
    for (unsigned char ch : s)
    {
        h ^= ch;
        h *= 1099511628211ULL;
    }
    return h;
}

// ------------------------------------------------------------------------------------------
// calibration primitives: quantile set, histogram, piecewise-linear table
// ------------------------------------------------------------------------------------------
struct Quant
{
    std::vector<std::pair<double, double>> pts; // (probability, value), sorted by probability

    bool Ok() const
    {
        return !pts.empty();
    }

    static Quant From(std::initializer_list<std::pair<double, double>> l)
    {
        Quant q;
        q.pts.assign(l.begin(), l.end());
        std::sort(q.pts.begin(), q.pts.end());
        return q;
    }

    static Quant FromJson(const JVal* v)
    {
        Quant q;
        if (!v || v->t != JVal::OBJ)
        {
            return q;
        }
        for (const auto& kv : v->o)
        {
            const std::string& k = kv.first;
            if (!kv.second.IsNum())
            {
                continue;
            }
            double p = -1;
            if (k == "min")
            {
                p = 0;
            }
            else if (k == "max")
            {
                p = 1;
            }
            else if (k.size() >= 2 && k[0] == 'p')
            {
                bool dig = true;
                for (size_t i = 1; i < k.size(); ++i)
                {
                    dig = dig && (std::isdigit(static_cast<unsigned char>(k[i])) || k[i] == '.');
                }
                if (dig)
                {
                    p = std::stod(k.substr(1)) / 100.0;
                }
            }
            if (p >= 0 && p <= 1)
            {
                q.pts.emplace_back(p, kv.second.Num());
            }
        }
        std::sort(q.pts.begin(), q.pts.end());
        return q;
    }

    double At(double u) const
    {
        if (pts.empty())
        {
            return 0;
        }
        if (u <= pts.front().first)
        {
            return pts.front().second;
        }
        if (u >= pts.back().first)
        {
            return pts.back().second;
        }
        for (size_t i = 1; i < pts.size(); ++i)
        {
            if (u <= pts[i].first)
            {
                double f = (u - pts[i - 1].first) / std::max(1e-12, pts[i].first - pts[i - 1].first);
                return pts[i - 1].second + f * (pts[i].second - pts[i - 1].second);
            }
        }
        return pts.back().second;
    }

    double Median() const
    {
        return At(0.5);
    }

    double Mean() const // trapezoid over the known quantiles
    {
        if (pts.size() < 2)
        {
            return pts.empty() ? 0 : pts[0].second;
        }
        double m = 0, w = 0;
        for (size_t i = 1; i < pts.size(); ++i)
        {
            double dp = pts[i].first - pts[i - 1].first;
            m += dp * 0.5 * (pts[i].second + pts[i - 1].second);
            w += dp;
        }
        return w > 0 ? m / w : pts[0].second;
    }

    std::string Json() const
    {
        std::ostringstream os;
        os << "{";
        for (size_t i = 0; i < pts.size(); ++i)
        {
            os << (i ? "," : "") << "\"p" << Fmt(pts[i].first * 100, 0) << "\":" << pts[i].second;
        }
        os << "}";
        return os.str();
    }
};

struct Hist
{
    std::vector<std::pair<double, double>> kv; // (value, weight)

    bool Ok() const
    {
        return !kv.empty();
    }

    static Hist From(std::initializer_list<std::pair<double, double>> l)
    {
        Hist h;
        h.kv.assign(l.begin(), l.end());
        return h;
    }

    static Hist FromJson(const JVal* v)
    {
        Hist h;
        if (!v || v->t != JVal::OBJ)
        {
            return h;
        }
        for (const auto& kv : v->o)
        {
            char* e = nullptr;
            double key = std::strtod(kv.first.c_str(), &e);
            if (e == kv.first.c_str() || !kv.second.IsNum())
            {
                continue;
            }
            if (kv.second.Num() > 0)
            {
                h.kv.emplace_back(key, kv.second.Num());
            }
        }
        return h;
    }

    double Sample(double u) const
    {
        double tot = 0;
        for (auto& p : kv)
        {
            tot += p.second;
        }
        double acc = 0;
        for (auto& p : kv)
        {
            acc += p.second / tot;
            if (u <= acc)
            {
                return p.first;
            }
        }
        return kv.back().first;
    }

    double ShareAtLeast(double x) const
    {
        double tot = 0, s = 0;
        for (auto& p : kv)
        {
            tot += p.second;
            if (p.first >= x)
            {
                s += p.second;
            }
        }
        return tot > 0 ? s / tot : 0;
    }

    std::string Json() const
    {
        std::ostringstream os;
        os << "{";
        for (size_t i = 0; i < kv.size(); ++i)
        {
            os << (i ? "," : "") << "\"" << kv[i].first << "\":" << kv[i].second;
        }
        os << "}";
        return os.str();
    }
};

struct Table
{
    std::vector<std::pair<double, double>> xy; // sorted by x

    bool Ok() const
    {
        return !xy.empty();
    }

    static Table From(std::initializer_list<std::pair<double, double>> l)
    {
        Table t;
        t.xy.assign(l.begin(), l.end());
        std::sort(t.xy.begin(), t.xy.end());
        return t;
    }

    static Table FromJson(const JVal* v)
    {
        Table t;
        if (!v)
        {
            return t;
        }
        if (v->t == JVal::ARR)
        {
            for (const auto& e : v->a)
            {
                if (e.t == JVal::ARR && e.a.size() >= 2 && e.a[0].IsNum() && e.a[1].IsNum())
                {
                    t.xy.emplace_back(e.a[0].Num(), e.a[1].Num());
                }
            }
        }
        std::sort(t.xy.begin(), t.xy.end());
        return t;
    }

    double At(double x) const
    {
        if (xy.empty())
        {
            return 0;
        }
        if (x <= xy.front().first)
        {
            return xy.front().second;
        }
        if (x >= xy.back().first)
        {
            return xy.back().second;
        }
        for (size_t i = 1; i < xy.size(); ++i)
        {
            if (x <= xy[i].first)
            {
                double f = (x - xy[i - 1].first) / std::max(1e-12, xy[i].first - xy[i - 1].first);
                return xy[i - 1].second + f * (xy[i].second - xy[i - 1].second);
            }
        }
        return xy.back().second;
    }

    std::string Json() const
    {
        std::ostringstream os;
        os << "[";
        for (size_t i = 0; i < xy.size(); ++i)
        {
            os << (i ? "," : "") << "[" << xy[i].first << "," << xy[i].second << "]";
        }
        os << "]";
        return os.str();
    }
};

// ------------------------------------------------------------------------------------------
// Calibration.  Every key optional.  Each lookup records whether the value came from
// the calibration file or from the FALLBACK TABLE below; manifest.json lists every fallback used.
//
// FALLBACK TABLE (single place for every constant the simulator may use without a calib file).
// Sources:
//   [RPM]  anonymised radio PM statistics of Network E
//   [INS]  anonymised Insight PM statistics
//   [ALM]  anonymised Insight alarm statistics
//   [DES]  example value (not a measurement)
//   [ASM]  model assumption, not a real-data number (override with calib "model.<name>")
// ------------------------------------------------------------------------------------------
struct CalibRecord
{
    std::string key, origin, source, value;
};

class Calib
{
  public:
    std::string file;
    std::string population = "(none)";
    JVal root;
    bool loaded = false;
    std::vector<CalibRecord> records;

    void Load(const std::string& path)
    {
        file = path;
        if (path.empty())
        {
            return;
        }
        std::ifstream t(path);
        if (!t)
        {
            Warn("calibration file " + path + " not found: every value uses its documented fallback");
            file = path + " (missing)";
            return;
        }
        root = LoadJsonFile(path);
        loaded = true;
        if (const JVal* p = root.Get("population"))
        {
            population = p->Str();
        }
    }

    const JVal* Find(const std::string& dotted) const
    {
        if (!loaded)
        {
            return nullptr;
        }
        const JVal* v = &root;
        for (const auto& k : Split(dotted, '.'))
        {
            if (!v)
            {
                return nullptr;
            }
            v = v->Get(k);
        }
        return v;
    }

    double Num(const std::string& key, double fb, const std::string& src)
    {
        const JVal* v = Find(key);
        if (v && v->IsNum())
        {
            Rec(key, "calib", "", Fmt(v->Num(), 6));
            return v->Num();
        }
        Rec(key, "fallback", src, Fmt(fb, 6));
        return fb;
    }

    Quant Q(const std::string& key, const Quant& fb, const std::string& src)
    {
        Quant q = Quant::FromJson(Find(key));
        if (q.Ok())
        {
            Rec(key, "calib", "", q.Json());
            return q;
        }
        Rec(key, "fallback", src, fb.Json());
        return fb;
    }

    // a value that may be a scalar or a quantile object (e.g. fades.rate_per_link_day)
    Quant QorNum(const std::string& key, const Quant& fb, const std::string& src)
    {
        const JVal* v = Find(key);
        if (v && v->IsNum())
        {
            Rec(key, "calib", "", Fmt(v->Num(), 6));
            return Quant::From({{0.5, v->Num()}});
        }
        return Q(key, fb, src);
    }

    Hist H(const std::string& key, const Hist& fb, const std::string& src)
    {
        Hist h = Hist::FromJson(Find(key));
        if (h.Ok())
        {
            Rec(key, "calib", "", h.Json());
            return h;
        }
        Rec(key, "fallback", src, fb.Json());
        return fb;
    }

    Table T(const std::string& key, const Table& fb, const std::string& src)
    {
        Table t = Table::FromJson(Find(key));
        if (t.Ok())
        {
            Rec(key, "calib", "", t.Json());
            return t;
        }
        Rec(key, "fallback", src, fb.Json());
        return fb;
    }

    std::vector<double> V24(const std::string& key, const std::vector<double>& fb, const std::string& src)
    {
        const JVal* v = Find(key);
        std::vector<double> out;
        if (v && v->t == JVal::ARR && v->a.size() == 24)
        {
            for (auto& e : v->a)
            {
                out.push_back(e.Num(0));
            }
        }
        else if (v && v->t == JVal::OBJ)
        {
            out.assign(24, 0);
            int n = 0;
            for (auto& kv : v->o)
            {
                int h = std::atoi(kv.first.c_str());
                if (h >= 0 && h < 24 && kv.second.IsNum())
                {
                    out[h] = kv.second.Num();
                    ++n;
                }
            }
            if (n != 24)
            {
                out.clear();
            }
        }
        if (out.size() == 24)
        {
            Rec(key, "calib", "", "[24 values]");
            return out;
        }
        Rec(key, "fallback", src, "[24 values]");
        return fb;
    }

    void Rec(const std::string& k, const std::string& o, const std::string& s, const std::string& v)
    {
        for (auto& r : records)
        {
            if (r.key == k)
            {
                return;
            }
        }
        records.push_back({k, o, s, v});
    }

    // ---------------------------------------------------------------- resolved parameters
    Quant rslNominal, tslDbm, mseNominal, xpiNominal, lengthKm;
    double xpicShare = 0;
    Hist carriersHist, freqHist, bwHist, maxProfileHist;
    std::vector<std::pair<int, double>> acmProfiles; // (profile, bitrate per carrier), empty -> formula
    // fix B9: per channel width tables (acm.profiles_by_bandwidth_mhz)
    std::map<double, std::vector<std::pair<int, double>>> acmProfilesByBw;
    std::vector<double> acmMseReq;                   // optional per-profile required MSE
    Table mseVsDepth;
    double wanderSigma = 0, wanderTau = 0, fastSigma = 0, fastTau = 0;
    std::vector<double> diurnalRsl;
    Quant fadeRate, fadeDepth, fadeDurMin;
    Table esGivenDepth;
    double esGt0Share = 0, sesGt0Share = 0;
    Quant esBurstS, bbeGivenGt0;
    double gapMissingShare = 0, netGapShare = 0;
    Quant gapRunBins;
    Quant netGapRunQ;                                // Phase 1 7.3
    double netGapMeanRun = 1, incompleteShare = 0; // Phase 1 7.3 / 7.2
    Quant utilAvgPct;
    std::vector<double> diurnalEth;
    double weekendFactor = 1, upDownRatio = 0.27;
    // P-1 rework; legacy = first-model values
    bool legacy = false;
    double siteShapeSd = 0, siteShiftShare = 0, siteShiftSdH = 0, slowSigma = 0, slowTau = 3600, rslT1AbsDbm = -50, mseDegradeDb = -34, rslOorAbsDbm = -85;
    Quant fadeMarginQ;
    // realism v1 step 0.1: per carrier-direction RX-level (1727) threshold, drawn once at load
    // from model.rsl_oor_threshold (inferred).  !legacy only.
    double oorShareTight = 0.005, oorMinHeadroomDb = 12;
    Quant oorTightOffsetQ, oorAbsQ;
    // [TC] realism v2 track TC: read when !legacy (ResolveTc), each used
    // only while its step is on.  3.1 ACM mode per device, 3.2 ATPC per device, 4.9 XPIC penalty, 2.5/2.10 fades.
    std::map<std::string, std::vector<std::pair<std::string, double>>> tcAcmMode; // device -> (mode, share)
    std::map<std::string, double> tcAtpcShare;                                    // device -> ATPC enabled share
    double tcAtpcRangeDb = 15, tcAtpcDeadbandDb = 3, tcAtpcGuardDb = 3, tcFixedSesExcessDb = 2, tcFixedBbePerEs = 10;
    Table tcXpicPen;
    Quant tcFadeTrueDurMin, tcCellRadiusKm, tcCellSize;
    double tcRateRho = -1, tcRateLenExp = 0.48, tcRateFreqExp = 0.29, tcClusterShare = 0.44, tcCellJoin = 0.6,
           tcCellLagMeanS = 600, tcCellHops = 2;
    std::vector<double> tcFadeHour;
    void ResolveTc()
    {
        auto dev = [](std::string k) {
            if (k.size() > 2 && k.compare(0, 2, "IP") == 0 && k[2] != '-')
            {
                k = "IP-" + k.substr(2); // calib IP20G -> simulator IP-20G
            }
            return k;
        };
        // 3.1 model.acm_mode.share_by_device {"IP-20G": {"Fixed": 0.994, "Adaptive": 0.006}, ..., "default": {...}}
        if (const JVal* m = Find("model.acm_mode.share_by_device"); m && m->t == JVal::OBJ)
        {
            for (const auto& kv : m->o)
            {
                for (const auto& s : kv.second.o)
                {
                    if (s.second.IsNum() && s.second.Num() > 0)
                    {
                        tcAcmMode[dev(kv.first)].emplace_back(s.first, s.second.Num());
                    }
                }
            }
        }
        Rec("model.acm_mode.share_by_device", tcAcmMode.empty() ? "fallback" : "calib",
            tcAcmMode.empty() ? "[DES] every radio link Adaptive (first-model behaviour)" : "",
            std::to_string(tcAcmMode.size()) + " device types");
        tcFixedSesExcessDb = Num("model.acm_mode.fixed_ses_excess_db", 2.0,
                                 "[ASM] 3.1: a Fixed carrier's second is SES when MSE exceeds its profile requirement by >= 2 dB");
        tcFixedBbePerEs = Num("model.acm_mode.fixed_bbe_per_es", 10, "[ASM] 3.1: blocks per ES second below that excess");
        // 3.2 model.atpc.share_by_device {"IP-20C": 0.229, ...}; range, dead band and guard above the RX thresholds
        if (const JVal* m = Find("model.atpc.share_by_device"); m && m->t == JVal::OBJ)
        {
            for (const auto& kv : m->o)
            {
                if (kv.second.IsNum())
                {
                    tcAtpcShare[dev(kv.first)] = kv.second.Num();
                }
            }
        }
        Rec("model.atpc.share_by_device", tcAtpcShare.empty() ? "fallback" : "calib",
            tcAtpcShare.empty() ? "[DES] model.atpc_share on every device (0 = ATPC off)" : "",
            std::to_string(tcAtpcShare.size()) + " device types");
        tcAtpcRangeDb = Num("model.atpc.range_db", 15, "[DATA] LTP atpc-range 15 dB (Network A, Network C)");
        tcAtpcDeadbandDb = Num("model.atpc.deadband_db", 3,
                               "[ASM] 3.2: TX moves only when the wanted back-off differs by > 3 dB (real TPL swings in "
                               "0.2-5 % of ATPC bins)");
        tcAtpcGuardDb = Num("model.atpc.guard_db", 3,
                            "[ASM] 3.2: set-point stays >= dead band + 3 dB above the RX-level (1727) threshold + "
                            "hysteresis and the LOF threshold + near-threshold band");
        // 4.9 acm.xpic_capacity_penalty_by_profile [[profile, fraction], ...] (MRMC script X vs N bitrates)
        tcXpicPen = T("acm.xpic_capacity_penalty_by_profile",
                      Table::From({{0, 0.024}, {4, 0.026}, {8, 0.010}, {10, 0.0001}, {12, 0.0}}),
                      "[DATA] LTP scripts mdN_A2828X vs A2828N: 2.4 % at rank 0, 2.6 % at 4, 1.0 % at 8, 0.01 % at 10");
        // 2.5 de-quantised fade duration (iterative fit on the simulator's own fade shape and 15-min run detector)
        tcFadeTrueDurMin = Q("fades.true_duration_min",
                             Quant::From({{0.0, 0.25},  {0.01, 0.25}, {0.05, 0.32}, {0.10, 0.46}, {0.15, 0.66},
                                          {0.20, 0.96}, {0.25, 1.39}, {0.30, 2.03}, {0.35, 2.99}, {0.40, 4.4},
                                          {0.45, 6.49}, {0.50, 9.52}, {0.55, 13.74}, {0.60, 19.34}, {0.65, 26.38},
                                          {0.70, 34.96}, {0.75, 45.62}, {0.80, 60.88}, {0.85, 86.09}, {0.90, 130.32},
                                          {0.925, 175.52}, {0.95, 261.97}, {0.975, 515.59}, {0.99, 1142.23},
                                          {0.995, 1747.53}, {1.0, 3000}}),
                             "[DATA] 2.5 Richardson-Lucy fit, Network A: true durations whose 15-min run "
                             "detector gives the real run lengths (p50 15 min)");
        tcRateRho = Num("fades.rate_coupling.rho", -1,
                        "[INF] 2.5 Gaussian-copula weight; -1 = sd(susceptibility)/sd(log per-link rate) per topology");
        tcRateLenExp = Num("fades.rate_coupling.len_exp", 0.48, "[DATA] 2.5 Network A per-end Poisson fit: rate ~ len^0.48");
        tcRateFreqExp = Num("fades.rate_coupling.freq_exp", 0.29, "[DATA] 2.5 Network A per-end Poisson fit: rate ~ f^0.29");
        tcClusterShare = Num("fades.cluster.share", 0.44,
                             "[DATA] 2.5 Network A: excess share of fades with a co-start within 100 km (against a "
                             "time-shifted copy)");
        tcCellJoin = Num("fades.cluster.join", 0.6, "[ASM] 2.5 probability that a link inside a cell fades");
        tcCellLagMeanS = Num("fades.cluster.lag_mean_s", 600,
                             "[ASM] 2.5 mean start lag of a cell member (real co-starts counted within +-1 bin)");
        tcCellHops = Num("fades.cluster.hops", 2, "[ASM] 2.5 cell radius in hops where a site has no coordinates");
        tcCellSize = Q("fades.cluster.size", Quant::From({{0.0, 2}, {0.50, 4}, {0.75, 8}, {0.90, 17}, {1.0, 40}}),
                       "[DATA] 2.5 Network A links per +-1-bin co-start chain (p50 4, p75 8, p90 17; upper bound, chains "
                       "include coincidences): caps a cell in dense topologies");
        tcCellRadiusKm = Q("fades.cluster.radius_km",
                           Quant::From({{0.0, 2}, {0.10, 5}, {0.21, 10}, {0.37, 20}, {0.71, 50}, {1.0, 100}}),
                           "[DATA] 2.5 Network A excess co-start share by distance (5/10/20/50/100 km)");
        // 2.10 hour-of-day profile of background fade starts (24 values, hour of the run's clock, mean 1)
        tcFadeHour = V24("fades.start_hour_profile",
                         {1.0439, 1.035,  1.1546, 1.1891, 1.2593, 1.3568, 1.4169, 1.4068, 1.5882, 1.2105, 0.9779, 0.7614,
                          0.7209, 0.5651, 0.7209, 0.6859, 0.6573, 0.7876, 0.8042, 0.7108, 0.8601, 0.7935, 1.0582, 1.2349},
                         "[DATA] 2.10 Network A, fade-run starts by hour (peak/mean 1.59)");
    }
    std::map<std::string, double> alarmRate;
    std::map<std::string, Quant> alarmDur;
    double pollDelayPerHop = 0, pollPeriod = 0, syncDelayPerHop = 0;

    struct SchedOp
    {
        std::string key;
        double period, phase, share, jitter;
        double active = 1; // realism v1 (0.7b): cycles_active_share (share is per ACTIVE cycle)
    };

    std::vector<SchedOp> schedOps;

    // realism v1 (0.7a): nested alarms.duration_s_by_key.<k> = {share_event, share_cleared, share_open,
    // cleared:{p10..p99}} written by the calibration program.  Quant::FromJson finds no top-level quantile
    // there, so every nuisance row was EVENT.  Read only when !legacy.
    struct AlarmStateModel
    {
        double pEvent = 0, pCleared = 0, pOpen = 0;
        Quant cleared; // duration of CLEARED rows (s); Network A/Network B p50 = 0 s (NE clear = raise)
    };

    std::map<std::string, AlarmStateModel> alarmState;

    // Phase 1 (items 4.1-4.4): device-aware link inventory, calib link.device_profiles,
    // built from the links of the measured network.
    // Joint draw device -> group type -> band (leaf class, length) -> bandwidth (carriers, position) -> TX ->
    // max profile (position).  Read only when !legacy; absent block = old independent draws.
    struct DevCfg
    {
        int nCar = 1;
        bool xpic = false, p11 = false;
        double w = 0;
    };

    struct DevProfile
    {
        std::vector<DevCfg> config;
        std::map<std::string, Hist> freqByClass; // "leaf|short" ... -> band (MHz) histogram
        std::map<int, double> bandCenter;         // band -> median real frequency in it
        std::map<std::string, Hist> bwBy;         // "single|leaf" ... -> bandwidth histogram
        Quant tx;                                 // planned TX power quantiles
        std::map<std::string, Hist> maxProf;      // "leaf" | "trunk" -> max profile histogram
    };

    bool devProfOk = false;
    std::vector<std::pair<std::string, double>> devShare;                           // A-end device per link
    std::map<std::string, std::vector<std::pair<std::string, double>>> devFar;      // A type -> Z type shares
    std::map<std::string, DevProfile> devProf;
    std::map<std::string, int> devPorts;                                             // radio ports per type
    double devLenSplitKm = 10;
    std::string devSource, devShareSource;

    // Phase 1 (!legacy only):
    // 5.3 alarms.device_share_by_key: share of a key's real rows per device; with the NE mix (devShare) it gives
    //     the per-device rate factor w_d = row share / NE share (renormalised: network total kept for the real mix)
    std::map<std::string, std::map<std::string, double>> keyDevShare;
    // 5.4 alarms.config_backup_sequence: one coupled sequence per NE in the real order
    std::vector<std::string> seqSteps;
    std::map<std::string, double> seqShare;
    std::map<std::string, Quant> seqLag;
    // 5.6 alarms.holdover_companions (present only where the real data has them: Network A)
    std::vector<std::pair<std::string, double>> holdComp; // key, share within 120 s
    std::map<std::string, Quant> holdLag;

    void ResolveCouplings()
    {
        if (const JVal* d = Find("alarms.device_share_by_key"); d && d->t == JVal::OBJ)
        {
            for (const auto& kv : d->o)
            {
                if (kv.second.t != JVal::OBJ)
                {
                    continue;
                }
                for (const auto& dv : kv.second.o)
                {
                    std::string k = dv.first;
                    if (k.size() > 2 && k.compare(0, 2, "IP") == 0 && k[2] != '-')
                    {
                        k = "IP-" + k.substr(2);
                    }
                    keyDevShare[kv.first][k] = dv.second.Num();
                }
            }
        }
        Rec("alarms.device_share_by_key", keyDevShare.empty() ? "fallback" : "calib",
            keyDevShare.empty() ? "[DES] background keys on every device (no device split)" : "",
            std::to_string(keyDevShare.size()) + " keys");
        if (const JVal* s = Find("alarms.config_backup_sequence"); s && s->t == JVal::OBJ)
        {
            if (const JVal* st = s->Get("steps"); st && st->t == JVal::ARR)
            {
                for (const auto& x : st->a)
                {
                    seqSteps.push_back(x.Str());
                }
            }
            if (const JVal* sh = s->Get("step_share"); sh && sh->t == JVal::OBJ)
            {
                for (const auto& kv : sh->o)
                {
                    seqShare[kv.first] = kv.second.Num();
                }
            }
            if (const JVal* lq = s->Get("lag_s_q"); lq && lq->t == JVal::OBJ)
            {
                for (const auto& kv : lq->o)
                {
                    seqLag[kv.first] = Quant::FromJson(&kv.second);
                }
            }
        }
        Rec("alarms.config_backup_sequence", seqSteps.size() >= 2 ? "calib" : "fallback",
            seqSteps.size() >= 2 ? "" : "[DES] independent scheduled keys", std::to_string(seqSteps.size()) + " steps");
        if (const JVal* h = Find("alarms.holdover_companions.keys"); h && h->t == JVal::OBJ)
        {
            for (const auto& kv : h->o)
            {
                const JVal* sh = kv.second.Get("share");
                if (sh && sh->IsNum())
                {
                    holdComp.emplace_back(kv.first, sh->Num());
                    holdLag[kv.first] = Quant::FromJson(kv.second.Get("lag_s_q"));
                }
            }
        }
        Rec("alarms.holdover_companions", holdComp.empty() ? "fallback" : "calib",
            holdComp.empty() ? "[DES] no holdover companions (the operator's data has none)" : "",
            std::to_string(holdComp.size()) + " keys");
    }

    void ResolveDeviceProfiles()
    {
        const JVal* r = Find("link.device_profiles");
        if (!r || r->t != JVal::OBJ)
        {
            Rec("link.device_profiles", "fallback", "[DES] independent link draws, every device IP-20C (first-model rule)", "{}");
            return;
        }
        auto shares = [](const JVal* v) {
            std::vector<std::pair<std::string, double>> out;
            if (v && v->t == JVal::OBJ)
            {
                for (const auto& kv : v->o)
                {
                    if (kv.second.IsNum() && kv.second.Num() > 0)
                    {
                        out.emplace_back(kv.first, kv.second.Num());
                    }
                }
            }
            return out;
        };
        if (const JVal* p = r->Get("radio_ports"); p && p->t == JVal::OBJ)
        {
            for (const auto& kv : p->o)
            {
                devPorts[kv.first] = static_cast<int>(kv.second.Num(1));
            }
        }
        // 4.1: device mix = calib link.device_type_hist (A end per logical link), else the
        // block's own "device"; only device types with real conventions (radio ports known; e.g. no IP50C)
        const JVal* hist = Find("link.device_type_hist");
        devShareSource = (hist && hist->t == JVal::OBJ) ? "link.device_type_hist" : "link.device_profiles.device";
        for (const auto& s : shares((hist && hist->t == JVal::OBJ) ? hist : r->Get("device")))
        {
            std::string k = s.first;
            if (k.size() > 2 && k.compare(0, 2, "IP") == 0 && k[2] != '-')
            {
                k = "IP-" + k.substr(2); // calib IP20S -> simulator IP-20S
            }
            if (devPorts.count(k))
            {
                devShare.emplace_back(k, s.second);
            }
        }
        if (const JVal* f = r->Get("far_device"); f && f->t == JVal::OBJ)
        {
            for (const auto& kv : f->o)
            {
                for (const auto& s : shares(&kv.second))
                {
                    if (devPorts.count(s.first))
                    {
                        devFar[kv.first].push_back(s);
                    }
                }
            }
        }
        if (const JVal* b = r->Get("by_device"); b && b->t == JVal::OBJ)
        {
            for (const auto& kv : b->o)
            {
                if (!devPorts.count(kv.first))
                {
                    continue;
                }
                DevProfile P;
                const JVal& d = kv.second;
                for (const auto& c : shares(d.Get("config")))
                {
                    auto parts = Split(c.first, '|');
                    if (parts.size() != 3)
                    {
                        continue;
                    }
                    DevCfg g;
                    g.nCar = std::max(1, std::atoi(parts[0].c_str()));
                    g.xpic = parts[1] == "1";
                    g.p11 = parts[2] == "1+1";
                    g.w = c.second;
                    P.config.push_back(g);
                }
                if (const JVal* m = d.Get("freq_by_class"); m && m->t == JVal::OBJ)
                {
                    for (const auto& c : m->o)
                    {
                        P.freqByClass[c.first] = Hist::FromJson(&c.second);
                    }
                }
                if (const JVal* m = d.Get("band_center_mhz"); m && m->t == JVal::OBJ)
                {
                    for (const auto& c : m->o)
                    {
                        P.bandCenter[std::atoi(c.first.c_str())] = c.second.Num();
                    }
                }
                if (const JVal* m = d.Get("bw_by"); m && m->t == JVal::OBJ)
                {
                    for (const auto& c : m->o)
                    {
                        P.bwBy[c.first] = Hist::FromJson(&c.second);
                    }
                }
                P.tx = Quant::FromJson(d.Get("tx_dbm_q"));
                if (const JVal* m = d.Get("max_profile_by_pos"); m && m->t == JVal::OBJ)
                {
                    for (const auto& c : m->o)
                    {
                        P.maxProf[c.first] = Hist::FromJson(&c.second);
                    }
                }
                devProf[kv.first] = P;
            }
        }
        if (const JVal* s = r->Get("length_split_km"); s && s->IsNum())
        {
            devLenSplitKm = s->Num();
        }
        devSource = r->Get("source") ? r->Get("source")->Str() : "link.device_profiles";
        devProfOk = !devShare.empty() && !devProf.empty();
        Rec("link.device_profiles", devProfOk ? "calib" : "fallback", devProfOk ? "" : "[DES] block without usable types",
            std::to_string(devShare.size()) + " device types, " + std::to_string(devProf.size()) + " profiles");
    }

    // model assumptions ([ASM]; overridable with calib model.<name>)
    double fadeMarginDb, rslT1BelowDb, mseNoiseSigma, mseNoiseTau, xpiNoiseSigma, xpiThreshold, xpiSentinel,
        utilThresholdPct, atpcShare, atpcRangeDb, acmHystDb, lofClearS, demandSigma, demandTau, specEff,
        wiredCapMbps, nearThrBandDb, carrierOffsetSigma, chronicShare, chronicMinDb, chronicMaxDb, rebootOffS,
        rebootOnS, routeHoldS, pktLossEsPer, pktLossSesPer, freqScaleRefGhz, rainFreqExp, sesPerEsBurst,
        mseLockDb, nmsClearPollS, alarmHystDb, rslT2BelowDb, tputThresholdPct, capThresholdPct;

    // [TB] track TB (radio PM statistics). Read only when !legacy and the
    // step is on; every key has a built-in default so that old calibration files still run.
    double tbScintSigma = 0, tbScintTau = 1, tbScintLinkLogSd = 0, tbScintPerDb = 0;      // 2.2
    double tbScintFadeTau = 180;                                                           // 2.2
    double tbMseLinkLogSd = 0, tbXpiTau = 60, tbXpiLinkLogSd = 0;                          // 2.6
    Quant tbBbePerEsQ;                                                                     // 2.8
    Table tbSesGivenEsDepth;                                                               // 2.8
    Table tbUasGivenDepth;                                                                 // 2.8u
    double tbUasScale = 1, tbUasMaxDepthBelowMarginDb = 6, tbUasRunMeanS = 20;            // 2.8u
    double tbMseThExcDb = -34;                                                             // 3.3
    std::map<double, std::map<int, double>> tbMseReqByBw;                                  // 3.3
    double tbMteStuckShare = 0, tbRt1StuckShare = 0;                                       // 3.4

    // 3.3: per-width MSE requirement of profile p (nearest width in the table), else the ladder's own value
    double TbMseReq(double bwMhz, int p, double req) const
    {
        if (tbMseReqByBw.empty() || bwMhz <= 0)
        {
            return req;
        }
        double bestD = 1e18;
        const std::map<int, double>* m = nullptr;
        for (const auto& kv : tbMseReqByBw)
        {
            double d = std::fabs(std::log(kv.first / bwMhz));
            if (d < bestD)
            {
                bestD = d;
                m = &kv.second;
            }
        }
        if (m)
        {
            auto it = m->find(p);
            if (it != m->end())
            {
                return it->second;
            }
        }
        return req;
    }

    void ResolveTB()
    {
        // every TB key lives in a section named after its step (realism_2_2 ...), read only when the step is on, so
        // --realismSkip restores the old behaviour even with the TB calibration block merged
        if (RealismOn("2.2"))
        {
            // the calibration's wander.fast_sigma_db assumes independent seconds (range ~6.5 sigma) while the
            // simulator runs it as a slow AR(1) (tau 810 s, 900-s range ~1.5 sigma): a separate fast term carries
            // the in-bin scintillation, fitted with the simulator's own clear-air process
            tbScintSigma = Num("realism_2_2.scint_sigma_db", 0.16,
                               "[DATA] TB 2.2 clear-air scintillation level (mean over links), Network A");
            tbScintTau = Num("realism_2_2.scint_tau_s", 1.0, "[DATA] TB 2.2 scintillation time constant, Network A");
            tbScintLinkLogSd = Num("realism_2_2.scint_link_logsd", 1.2,
                                   "[DATA] TB 2.2 per-link spread of the clear-air scintillation level (log-sd)");
            tbScintPerDb = Num("realism_2_2.scint_fade_per_db", 0.10,
                               "[INF] TB 2.2 fade-part sigma per dB of background fade depth (simulator k-scan under an LOF-rate constraint); 0 in every calibration (Network B LOF overshoot)");
            tbScintFadeTau = Num("realism_2_2.scint_fade_tau_s", 180,
                                 "[ASM] TB 2.2 time constant of the fade part (1 s made LOF flap x50-100; 180 s keeps LOF rows near the real rate)");
        }
        if (RealismOn("2.6"))
        {
            // overrides the base's model.mse_noise_sigma_db / model.xpi_noise_sigma_db ([ASM] 0.3 / 1.0) only when on
            mseNoiseSigma = Num("realism_2_6.mse_sigma_db", 0.14,
                                "[DATA] TB 2.6 MSE noise sigma (tau model.mse_noise_tau_s), Network A");
            xpiNoiseSigma = Num("realism_2_6.xpi_sigma_db", 2.0, "[DATA] TB 2.6 XPI noise sigma, Network A");
            tbMseLinkLogSd = Num("realism_2_6.mse_link_logsd", 0.6,
                                 "[DATA] TB 2.6 per carrier-direction MSE noise level (log-sd)");
            tbXpiTau = Num("realism_2_6.xpi_tau_s", 60, "[ASM] TB 2.6 XPI noise time constant (was hard-coded 60 s)");
            tbXpiLinkLogSd = Num("realism_2_6.xpi_link_logsd", 0.9,
                                 "[DATA] TB 2.6 per carrier-direction XPI noise level (log-sd)");
        }
        if (RealismOn("2.8"))
        {
            tbBbePerEsQ = Q("realism_2_8.bbe_per_es_s",
                            Quant::From({{0.10, 1}, {0.25, 1}, {0.50, 1}, {0.75, 4}, {0.90, 24.7}, {0.95, 36.4},
                                         {0.99, 75.8}}),
                            "[DATA] TB 2.8 BBE / (ES - SES) per bin, Network A");
            // P(SES>0 | ES>0) by bin depth in bins without UAS: the burst's own SES chance; the near-threshold band
            // [ASM] is dropped (stacked on top it gave SES|ES 0.28-0.44 vs real 0.13-0.21)
            tbSesGivenEsDepth = T("realism_2_8.ses_given_es_by_depth",
                                  Table::From({{1.5, 0.018}, {4.5, 0.053}, {8, 0.222}, {12.5, 0.255}, {17.5, 0.361},
                                               {25, 0.610}, {35, 0.833}}),
                                  "[DATA] TB 2.8 P(SES>0|ES>0, no UAS) by bin depth, Network A");
        }
        if (RealismOn("2.8u"))
        {
            tbUasGivenDepth = T("g826.uas_given_depth",
                                Table::From({{1, 0.0002}, {5, 0.0003}, {9, 0.0033}, {13, 0.010}, {17, 0.099},
                                             {21, 0.048}, {25, 0.033}, {29, 0.060}}),
                                "[DATA] Network A g826.uas_given_depth (bin share with UAS > 0 by bin depth)");
            tbUasScale = Num("realism_2_8u.hazard_scale", 1.0, "[INF] TB 2.8u hazard = -ln(1-P(depth))/900 x scale");
            tbUasMaxDepthBelowMarginDb = Num("realism_2_8u.stop_below_margin_db", 6,
                                             "[ASM] TB 2.8u no extra runs within 6 dB of the LOF threshold (LOF gives UAS there)");
            tbUasRunMeanS = Num("realism_2_8u.run_extra_mean_s", 20, "[ASM] TB 2.8u SES run = 10 s + Exp(mean 20 s)");
        }
        if (RealismOn("3.3"))
        {
            tbMseThExcDb = Num("realism_3_3.mse_th_exc_db", mseDegradeDb,
                               "[INS] TB 3.3 MSE_TH_EXC counter threshold = the measured -34 dB switch level, all links");
            for (const char* kb : {"realism_3_3.mse_req_db_by_bandwidth_mhz"})
            {
                const JVal* bv = Find(kb);
                if (!bv || bv->t != JVal::OBJ)
                {
                    Rec(kb, "fallback", "[ASM] TB 3.3 no per-width MSE requirement: ladder formula", "{}");
                    continue;
                }
                for (const auto& kv : bv->o)
                {
                    char* end = nullptr;
                    double bw = std::strtod(kv.first.c_str(), &end);
                    if (end == kv.first.c_str() || kv.second.t != JVal::OBJ)
                    {
                        continue;
                    }
                    for (const auto& pe : kv.second.o)
                    {
                        if (pe.second.IsNum())
                        {
                            tbMseReqByBw[bw][std::atoi(pe.first.c_str())] = pe.second.Num();
                        }
                    }
                }
                Rec(kb, "calib", "", std::to_string(tbMseReqByBw.size()) + " widths");
            }
            // per-width tables may also carry mse_req_db per profile (the ladder builder ignored it when byBw)
            if (const JVal* bv = Find("acm.profiles_by_bandwidth_mhz"); bv && bv->t == JVal::OBJ)
            {
                for (const auto& kv : bv->o)
                {
                    char* end = nullptr;
                    double bw = std::strtod(kv.first.c_str(), &end);
                    if (end == kv.first.c_str() || kv.second.t != JVal::ARR)
                    {
                        continue;
                    }
                    for (const auto& e : kv.second.a)
                    {
                        const JVal* p = e.Get("profile");
                        const JVal* mr = e.Get("mse_req_db");
                        if (p && mr && p->IsNum() && mr->IsNum() && !tbMseReqByBw[bw].count(static_cast<int>(p->Num())))
                        {
                            tbMseReqByBw[bw][static_cast<int>(p->Num())] = mr->Num();
                        }
                    }
                    if (tbMseReqByBw[bw].empty())
                    {
                        tbMseReqByBw.erase(bw);
                    }
                }
            }
        }
        if (RealismOn("3.4"))
        {
            tbMteStuckShare = Num("realism_3_4.mse_th_exc_stuck_share", 0.0,
                                  "[DATA] TB 3.4 extra carrier-ends with MSE_TH_EXC stuck at 900 (beyond the MSE level)");
            tbRt1StuckShare = Num("realism_3_4.rsl_t1_stuck_share", 0.0,
                                  "[DATA] TB 3.4 extra carrier-ends with RSL_T1 stuck at 900 (beyond the RSL level)");
        }
    }

    void Resolve()
    {
        // ---- link population ([RPM] unless noted)
        rslNominal = Q("link.rsl_nominal_dbm",
                       Quant::From({{0.01, -55.8}, {0.05, -49.3}, {0.10, -47.0}, {0.25, -44.1}, {0.50, -39.8},
                                    {0.75, -36.6}, {0.90, -34.3}, {0.95, -32.8}, {0.99, -31.3}}),
                       "[RPM] radio.rsl.nominal_per_mo_dbm");
        tslDbm = Q("link.tsl_dbm",
                   Quant::From({{0.01, 1.0}, {0.05, 9.0}, {0.10, 11.0}, {0.25, 16.0}, {0.50, 17.5}, {0.75, 20.0},
                                {0.90, 22.0}, {0.99, 26.0}}),
                   "[RPM] radio.tx_power.static_per_mo_dbm");
        mseNominal = Q("link.mse_nominal_db",
                       Quant::From({{0.01, -47.2}, {0.05, -46.4}, {0.10, -45.8}, {0.25, -44.4}, {0.50, -42.8},
                                    {0.75, -41.0}}),
                       "[RPM] radio.mse.max_mse_db p01..p75 (fade-affected tail excluded)");
        xpiNominal = Q("link.xpi_nominal_db",
                       Quant::From({{0.01, 21}, {0.05, 25}, {0.10, 27}, {0.25, 29}, {0.50, 32}, {0.75, 35},
                                    {0.90, 38}, {0.95, 40}, {0.99, 50}}),
                       "[RPM] radio.xpi.nominal_per_mo_db");
        xpicShare = Num("link.xpic_share", 0.5687, "[RPM] radio.xpi.share_links_xpic");
        carriersHist = H("link.carriers_hist", Hist::From({{1, 0.4703}, {2, 0.3676}, {3, 0.0054}, {4, 0.1568}}),
                         "[RPM] radio MOs per (site,neighbor) histogram");
        freqHist = H("link.freq_mhz_hist", Hist::From({{15000, 1}}),
                     "[INS] 15 GHz dominates");
        bwHist = H("link.bandwidth_mhz_hist", Hist::From({{56, 1}}), "[DES] example 56 MHz (not measured)");
        lengthKm = Q("link.length_km",
                     Quant::From({{0.0, 0.22}, {0.10, 1.48}, {0.25, 2.36}, {0.50, 3.83}, {0.75, 5.9}, {0.90, 8.78},
                                  {1.0, 14.5}}),
                     "[INS] planned path lengths");

        // ---- ACM
        if (const JVal* pv = Find("acm.profiles"); pv && pv->t == JVal::ARR && !pv->a.empty())
        {
            for (const auto& e : pv->a)
            {
                const JVal* p = e.Get("profile");
                const JVal* br = e.Get("bitrate_mbps");
                if (p && br && p->IsNum() && br->IsNum())
                {
                    acmProfiles.emplace_back(static_cast<int>(p->Num()), br->Num());
                    const JVal* mr = e.Get("mse_req_db");
                    acmMseReq.push_back(mr && mr->IsNum() ? mr->Num() : std::nan(""));
                }
            }
        }
        // fix B9: acm.profiles pools every channel width (Network A: profile 7 =
        // 395 Mbit/s but 8 = 225, 1 > 2, 4 > 5), so used as an absolute per-carrier rate a down-shift
        // could RAISE capacity and a 56 MHz link could get a 7 MHz rate (a link saturated
        // without any fault).  Use the per-width table of the link's width when the
        // calibration has one; the ladder is made monotone below in any case.
        if (const JVal* bv = Find("acm.profiles_by_bandwidth_mhz"); bv && bv->t == JVal::OBJ)
        {
            for (const auto& kv : bv->o)
            {
                if (kv.second.t != JVal::ARR)
                {
                    continue;
                }
                std::vector<std::pair<int, double>> tab;
                for (const auto& e : kv.second.a)
                {
                    const JVal* p = e.Get("profile");
                    const JVal* br = e.Get("bitrate_mbps");
                    if (p && br && p->IsNum() && br->IsNum())
                    {
                        tab.emplace_back(static_cast<int>(p->Num()), br->Num());
                    }
                }
                char* end = nullptr;
                double bw = std::strtod(kv.first.c_str(), &end);
                if (!tab.empty() && end != kv.first.c_str())
                {
                    acmProfilesByBw[bw] = tab;
                }
            }
            if (!acmProfilesByBw.empty())
            {
                Rec("acm.profiles_by_bandwidth_mhz", "calib", "", std::to_string(acmProfilesByBw.size()) + " widths");
            }
        }
        if (!acmProfiles.empty())
        {
            Rec("acm.profiles", "calib", "", std::to_string(acmProfiles.size()) + " profiles");
        }
        else
        {
            Rec("acm.profiles", "fallback",
                "[ASM] bitrate = bandwidth_mhz * bits(profile) * spec_eff (bits 1..12 for profiles 0..12)",
                "formula");
        }
        maxProfileHist = H("acm.max_profile_hist", Hist::From({{10, 1}}),
                           "[INS] per-link max profile median 10");
        mseVsDepth =
            T("mse_vs_depth",
              Table::From({{0, -43.5}, {1, -43.0}, {3, -42.6}, {5, -42.3}, {7, -41.9}, {9, -40.4}, {12.5, -38.2},
                           {17.5, -34.3}, {25, -26.4}, {30, -0.1}}),
              "[RPM] radio.mse.max_mse_vs_depth p50 at bucket mid-points");

        // ---- wander ([RPM] autocorrelation 0.881/0.705/0.168 at 15 min/1 h/6 h fitted by two AR(1) terms
        //      with weights 0.905/0.095, tau 14400 s / 810 s; total std 1.1 dB from residual_max_rsl_db p10/p90)
        wanderSigma = Num("wander.sigma_db", 1.05, "[RPM] fit: sqrt(0.905)*1.1 dB");
        wanderTau = Num("wander.tau_s", 14400, "[RPM] fit to autocorrelation lags");
        fastSigma = Num("wander.fast_sigma_db", 0.34, "[RPM] fit: sqrt(0.095)*1.1 dB");
        fastTau = Num("wander.fast_tau_s", 810, "[RPM] fit to autocorrelation lags");
        diurnalRsl = V24("wander.diurnal_db_by_hour",
                         {-0.10, -0.15, -0.18, -0.24, -0.24, -0.23, -0.19, -0.04, 0.09,  0.19,  0.28,  0.36,
                          0.42,  0.49,  0.47,  0.42,  0.34,  0.24,  0.13,  0.04,  -0.02, -0.05, -0.07, -0.09},
                         "[RPM] radio.wander.diurnal_residual_by_hour");

        // ---- background fades
        // fix B11: fades.rate_per_link_day is one number (every link the same
        // rate); the calibration also has the per-link distribution, which is what the per-link
        // draw below (C.fadeRate.At(r.U())) is meant to sample.
        fadeRate = QorNum(Find("fades.rate_per_link_day_per_link") ? "fades.rate_per_link_day_per_link"
                                                                     : "fades.rate_per_link_day",
                          Quant::From({{0.01, 0}, {0.10, 0}, {0.25, 0.14}, {0.50, 0.42}, {0.75, 0.98}, {0.90, 1.4},
                                       {0.95, 1.96}, {0.99, 4.16}}),
                          "[RPM] radio.fades.events_ge10db.rate_per_mo_day");
        fadeDepth = Q("fades.depth_db",
                      Quant::From({{0.0, 10.0}, {0.10, 10.95}, {0.25, 12.59}, {0.50, 16.24}, {0.75, 22.48},
                                   {0.90, 30.72}, {0.95, 36.96}, {0.99, 50.0}}),
                      "[RPM] derived: 10 dB + Exp(mean 9.0 dB) so that P(>=20|>=10)=0.14/0.42 "
                      "(events_ge20db / events_ge10db rate p50)");
        fadeDurMin = Q("fades.duration_min",
                       Quant::From({{0.01, 15}, {0.25, 15}, {0.50, 30}, {0.75, 45}, {0.90, 75}, {0.95, 120},
                                    {0.99, 406}}),
                       "[RPM] radio.fades.events_ge10db.duration_min");

        // ---- G.826
        esGivenDepth = T("g826.es_given_depth", Table::From({{3, 0.0112}, {8, 0.0788}, {15, 0.0852}, {25, 0.2554}}),
                         "[RPM] radio.g826.share_es_gt0_by_depth at bucket mid-points (per-bin share)");
        esGt0Share = Num("g826.es_gt0_share", 0.0155, "[RPM] radio.g826.share_bins_es_gt0 (validation target)");
        sesGt0Share = Num("g826.ses_gt0_share", 0.0001, "[RPM] radio.g826.share_bins_ses_gt0");
        // fix B11: the calibration names this g826.es_s_when_gt0 (ES seconds in a
        // bin given ES > 0); the old key was never found, so the fallback was used silently.
        esBurstS = Q(Find("g826.es_s_when_gt0") ? "g826.es_s_when_gt0" : "g826.es_given_gt0",
                     Quant::From({{0.01, 1}, {0.25, 1}, {0.50, 3}, {0.75, 15}, {0.90, 77}, {0.95, 127},
                                  {0.99, 672}}),
                     "[RPM] radio.g826.es_given_gt0 (used as ES burst length, s)");
        bbeGivenGt0 = Q("g826.bbe_given_gt0",
                        Quant::From({{0.01, 1}, {0.25, 2}, {0.50, 9}, {0.75, 1264}, {0.90, 9991}, {0.95, 41335},
                                     {0.99, 161612}}),
                        "[RPM] radio.g826.bbe_given_gt0 (BBE per burst)");

        // ---- PM gaps
        gapMissingShare = Num("pm_gaps.missing_share", 0.0345, "[RPM] pm_gaps.site_bin_missing_share");
        gapRunBins = Q("pm_gaps.run_bins",
                       Quant::From({{0.01, 1}, {0.05, 3}, {0.10, 4}, {0.25, 6}, {0.50, 16}, {0.90, 16},
                                    {0.95, 28}, {0.99, 96}}),
                       "[RPM] pm_gaps.gap_run_len_bins");
        // fix B1: StartBin() uses netGapShare as the per-bin probability of a
        // network-wide PM gap.  pm_gaps.network_gap_share is NOT that: the calibration program
        // defines it as the share of the *missing link-bins* that fall in network-wide gaps
        // (Network A 0.73, Network B 0.34), so 73 % of all bins had no PM at all.  The per-bin
        // probability is pm_gaps.network_gap_timestamp_share (Network A 0.012, Network B 0.0006).
        netGapShare = Num("pm_gaps.network_gap_timestamp_share", 0.0,
                          "[ASM] not measured in fallback source -> mode off");
        if (!legacy)
        {
            // Phase 1 7.3: network-wide PM gaps are rare events with the real run lengths (not 1-bin draws)
            netGapRunQ = Q("pm_gaps.network_gap_run_bins", Quant::From({{0.5, 1}}),
                           "[ASM] 1-bin network gaps (no measured run lengths)");
            const JVal* mr = Find("pm_gaps.network_gap_run_bins.mean");
            netGapMeanRun = (mr && mr->IsNum()) ? std::max(1.0, mr->Num()) : std::max(1.0, netGapRunQ.Mean());
            // Phase 1 7.2: INCOMPLETE_INTEGRITY is an NE-persistent flag (Network A: 92-95 % of flagged rows from
            // carrier-ends flagged in >= 90 % of their bins)
            incompleteShare = Num("pm_gaps.incomplete_integrity_flag_share", 0.0,
                                  "[ASM] INCOMPLETE_INTEGRITY never set (not measured)");
        }
        if (netGapShare > 0.0)
        {
            // missing_share counts the network-wide gaps too; the per-NE gap process should only
            // produce the rest (share of missing bins NOT in network-wide gaps).
            gapMissingShare *= std::max(0.0, 1.0 - Num("pm_gaps.network_gap_share", 0.0, "[CAL] pm_gaps"));
        }

        // ---- Ethernet demand
        utilAvgPct = Q("eth.util_avg_pct",
                       Quant::From({{0.01, 0}, {0.25, 0}, {0.50, 0.7}, {0.75, 3.8}, {0.90, 11.9}, {0.95, 18.9},
                                    {0.99, 42.7}}),
                       "[RPM] eth.util_tx_mean_pct (per port-bin)");
        diurnalEth = V24("eth.diurnal_by_hour",
                         {0.86,  0.571, 0.396, 0.307, 0.267, 0.321, 0.508, 0.769, 0.92, 0.997, 1.048, 1.079,
                          1.139, 1.196, 1.246, 1.271, 1.316, 1.352, 1.362, 1.442, 1.523, 1.52, 1.42, 1.17},
                         "[RPM] eth.diurnal_mean_tput_by_hour.tx_envelope_rel_to_daily_mean");
        weekendFactor = legacy ? Num("eth.weekend_factor", 1.0, "[ASM] not measured as a factor in fallback source")
                               : Num("eth.weekend_factor", 1.12,
                                     "[RPM] Sat/Sun mean Tx throughput 1.13/1.12 of the weekly mean");
        if (!legacy)
        {
            siteShapeSd = Num("eth.site_shape_logsd", 0.25,
                              "[RPM] per-port daily-shape correlation with the network: median 0.94, p10 0.69");
            siteShiftShare = Num("eth.site_shift_share", 0.15,
                                 "[RPM] exceptions: real per-port daily-shape correlation p10 0.69");
            siteShiftSdH = Num("eth.site_shift_sd_h", 3.0, "[ASM] daily-shape time shift of exception sites (h)");
            slowSigma = Num("eth.slow_sigma", 0.45, "[RPM] per-port bin-to-bin CV of mean throughput, median 0.50");
            slowTau = Num("eth.slow_tau_s", 3600, "[ASM] slow demand drift time constant");
        }
        upDownRatio = Num("eth.up_down_ratio", 0.269, "[RPM] from asymmetry_pct_busy_ports p50 78.8% (21.2/78.8)");

        // ---- alarms / propagation
        if (const JVal* ar = Find("alarms.rate_per_ne_day_by_key"); ar && ar->t == JVal::OBJ)
        {
            for (auto& kv : ar->o)
            {
                alarmRate[kv.first] = kv.second.Num(0);
                alarmDur[kv.first] = Quant::FromJson(Find("alarms.duration_s_by_key." + kv.first));
            }
            Rec("alarms.rate_per_ne_day_by_key", "calib", "", std::to_string(alarmRate.size()) + " keys");
        }
        else
        {
            Rec("alarms.rate_per_ne_day_by_key", "fallback", "[ASM] none: no background nuisance alarms", "{}");
        }
        pollDelayPerHop = Q("propagation.poll_delay_s_per_hop", Quant::From({{0.5, 33}}),
                            "[ALM] Network A LC_MASS hop1->hop2 +33 s, RADIO_TO_MGMT hop-1 32 s")
                              .Median();
        // fix B10: the calibration writes this key per hop count
        // ({"1": {p50: 75, ...}, "2": {p50: 130}, ...}), which Q() cannot parse, so the 33 s/hop
        // fallback was used silently.  Per-hop delay = least-squares slope (through 0) of the p50
        // delay vs hop count (Network A: 73 s/hop).
        if (const JVal* pv = Find("propagation.poll_delay_s_per_hop"); pv && pv->t == JVal::OBJ && pv->Get("1"))
        {
            double sxy = 0, sxx = 0;
            for (const auto& kv : pv->o)
            {
                char* end = nullptr;
                double h = std::strtod(kv.first.c_str(), &end);
                const JVal* m = kv.second.Get("p50");
                if (end != kv.first.c_str() && h > 0 && m && m->IsNum())
                {
                    sxy += h * m->Num();
                    sxx += h * h;
                }
            }
            if (sxx > 0)
            {
                pollDelayPerHop = sxy / sxx;
                records.erase(std::remove_if(records.begin(), records.end(),
                                             [](const auto& r) { return r.key == "propagation.poll_delay_s_per_hop"; }),
                              records.end());
                Rec("propagation.poll_delay_s_per_hop", "calib", "per-hop p50, slope", Fmt(pollDelayPerHop, 2));
            }
        }
        pollPeriod = Num("propagation.poll_period_s", 150,
                         "[ALM] Network A LC_MASS hop-1 median 75 s = half a poll period");
        syncDelayPerHop = Num("propagation.sync_delay_s_per_hop", 83, "[ALM] Network A SYNC_CASCADE hop-1 median 83 s");
        if (const JVal* so = Find("scheduled_ops"); so && so->t == JVal::ARR)
        {
            for (auto& e : so->a)
            {
                SchedOp op;
                op.key = e.Get("alarm_key") ? e.Get("alarm_key")->Str() : "config_backup";
                op.period = e.Get("period_s") ? e.Get("period_s")->Num(86400) : 86400;
                op.phase = e.Get("phase_s") ? e.Get("phase_s")->Num(0) : 0;
                op.share = e.Get("share_ne") ? e.Get("share_ne")->Num(0.1) : 0.1;
                op.jitter = e.Get("jitter_s") ? e.Get("jitter_s")->Num(12) : 12;
                if (const JVal* ca = e.Get("cycles_active_share"); ca && ca->IsNum())
                {
                    op.active = std::max(0.0, std::min(1.0, ca->Num())); // used only when !legacy (0.7b)
                }
                schedOps.push_back(op);
            }
            Rec("scheduled_ops", "calib", "", std::to_string(schedOps.size()) + " ops");
        }
        else
        {
            Rec("scheduled_ops", "fallback", "[ASM] none in background (use N-6 explicitly)", "[]");
        }
        if (!legacy)
        {
            ResolveAlarmStates();
        }

        // ---- model assumptions ([ASM] unless noted)
        fadeMarginDb = Num("model.fade_margin_db", 30,
                           "[ASM] rx_threshold = designed_rsl - 30 dB; [RPM] max MSE saturates (-0.1) at depth >= 30 dB");
        rslT1BelowDb = Num("model.rsl_t1_below_designed_db", 10, "[ASM] RSL_T1 = designed - 10 dB (fade10 definition)");
        mseNoiseSigma = Num("model.mse_noise_sigma_db", 0.3, "[ASM] per-second MSE jitter ([RPM] spread p50 0.8 dB)");
        mseNoiseTau = Num("model.mse_noise_tau_s", 30, "[ASM]");
        xpiNoiseSigma = Num("model.xpi_noise_sigma_db", 1.0, "[ASM]");
        xpiThreshold = Num("model.xpi_threshold_db", 15, "[ASM] TH_XPIC threshold");
        xpiSentinel = Num("model.xpi_sentinel", 0, "[INS] XPI reads 0 when XPIC is not active");
        utilThresholdPct = Num("model.util_threshold_pct", 90, "[ASM] util_exceed_s threshold");
        atpcShare = Num("model.atpc_share", 0.0, "[RPM] ATPC within-bin swing 0 in 99.8% of bins -> ATPC off");
        atpcRangeDb = Num("model.atpc_range_db", 10, "[ASM]");
        acmHystDb = Num("model.acm_hyst_db", 1.0, "[ASM] ACM up-shift hysteresis");
        lofClearS = Num("model.lof_clear_s", 3, "[ASM] radio LOF alarm clear debounce");
        if (legacy)
        {
            demandSigma = Num("model.demand_sigma", 0.25, "[ASM] per-site multiplicative demand noise (log-sd)");
            demandTau = Num("model.demand_tau_s", 120, "[ASM]");
        }
        else
        {
            // fast noise sized so the expected in-bin peak/mean of a site's demand equals the population's
            // median Insight PU/AU (eth.peak_to_avg_util_ratio.p50): exp(k s - s^2/2) = r, where k is the
            // expected in-bin maximum of the noise in sd units.  k = 2.64 was fitted on a 24-h
            // run (k = 2.2, the iid value for ~45 independent seconds, gave peak/mean 3.9 for r = 3.0,
            // because the daily shape and the slow drift add to the in-bin peak)
            const JVal* pr = Find("eth.peak_to_avg_util_ratio.p50");
            if (pr && pr->IsNum() && pr->Num() > 1.05)
            {
                const double k = 2.64;
                double r = std::min(20.0, pr->Num()), lo = 0, hi = k;
                for (int it = 0; it < 60; ++it)
                {
                    double m = 0.5 * (lo + hi);
                    (std::exp(k * m - 0.5 * m * m) < r ? lo : hi) = m;
                }
                demandSigma = 0.5 * (lo + hi);
                Rec("model.demand_sigma", "calib", "derived from eth.peak_to_avg_util_ratio.p50",
                    Fmt(demandSigma, 6));
            }
            else
            {
                demandSigma = Num("model.demand_sigma", 0.35,
                                  "[RPM] fast noise: in-bin peak/mean of Ethernet throughput, median 2.0");
            }
            demandTau = Num("model.demand_tau_s", 10, "[ASM] fast demand noise time constant");
            rslT1AbsDbm = Num("model.rsl_t1_abs_dbm", -50,
                              "[INS] Network A RSL_T1 counter switches at about -50 dBm");
            rslOorAbsDbm = Num("model.rsl_oor_abs_dbm", -85,
                               "[INS] 1727 onsets (deduplicated): bin-min RSL p75 -87, median -95 dBm in Network A");
            mseDegradeDb = Num("model.mse_degrade_db", -34,
                               "[INS] Network A MSE_TH_EXC counter switches at about -34 dB");
            // step 0.1: per-link 1727 threshold model (no export carries the configured value)
            oorShareTight = Num("model.rsl_oor_threshold.share_tight", 0.005,
                                "[INF] D1: share of carrier ends whose 1727 fires 5-15 dB below clear air");
            oorTightOffsetQ = Q("model.rsl_oor_threshold.tight_offset_db_q",
                                Quant::From({{0.10, 6}, {0.25, 8}, {0.50, 10.5}, {0.75, 13.5}, {0.90, 15}}),
                                "[INF] D1: smallest fade offset below clear air at a 1727 onset of the tight ends");
            oorAbsQ = Q("model.rsl_oor_threshold.abs_dbm_q",
                        Quant::From({{0.05, -97}, {0.10, -95}, {0.25, -91}, {0.50, -87}, {0.75, -84}, {0.90, -81}, {0.95, -78}}),
                        "[INF] D1: absolute 1727 trigger (per-end onset bin-min lower bounds, Network A/Network B/Network D)");
            oorMinHeadroomDb = Num("model.rsl_oor_threshold.min_headroom_db", 12,
                                   "[ASM] D1: an absolute draw never sits closer than 12 dB below clear air");
            fadeMarginQ = Q("model.fade_margin_db_q",
                            Quant::From({{0.10, 24}, {0.25, 30}, {0.50, 35}, {0.75, 39}, {0.90, 44}}),
                            "[INS] Network A LOF onset: bin-min RSL below the link's normal level");
            ResolveDeviceProfiles(); // Phase 1
            ResolveCouplings();      // Phase 1
            ResolveTc();             // [TC] 2.5 2.10 3.1 3.2 4.9
        }
        specEff = Num("model.spec_eff", 0.76, "[ASM] 56 MHz x 11 bits x 0.76 = 467 Mbps ([RPM] dominant capacity level)");
        wiredCapMbps = Num("model.wired_capacity_mbps", 1000, "[ASM] GE port");
        nearThrBandDb = Num("model.near_threshold_band_db", 3, "[ASM] SES probability ramps in the last 3 dB above threshold");
        carrierOffsetSigma = Num("model.carrier_offset_sigma_db", 1.0, "[ASM] per carrier/direction nominal spread");
        chronicShare = Num("model.chronic_share", 0.054, "[RPM] share of links that run below their designed level");
        chronicMinDb = Num("model.chronic_min_db", 6.4, "[RPM] extra_attenuation_links range");
        chronicMaxDb = Num("model.chronic_max_db", 21.4, "[RPM] extra_attenuation_links range");
        rebootOffS = Num("model.reboot_off_s", 90, "[ASM] P-17 reboot outage length");
        rebootOnS = Num("model.reboot_on_s", 600, "[ASM] P-17 reboot up-time between reboots");
        routeHoldS = Num("model.route_hold_s", 10, "[ASM] a link re-enters routing after 10 s clean");
        pktLossEsPer = Num("model.per_es_second", 0.01, "[ASM] packet error rate in an ES second");
        pktLossSesPer = Num("model.per_ses_second", 0.3, "[ASM] G.826 SES = >=30% errored blocks");
        freqScaleRefGhz = Num("model.rain_ref_ghz", 18, "[ASM] P-14 depth_db is defined at 18 GHz");
        rainFreqExp = Num("model.rain_freq_exp", 1.0, "[ASM] attenuation scales (f/18 GHz)^1");
        sesPerEsBurst = Num("model.ses_per_es_burst", esGt0Share > 0 ? sesGt0Share / esGt0Share : 0.0065,
                            "[RPM] ses_gt0_share / es_gt0_share");
        mseLockDb = Num("model.mse_lock_db", -3.0, "[ASM] demodulator unlocks above -3 dB MSE");
        rslT2BelowDb = Num("model.rsl_t2_below_designed_db", 20, "[ASM] RSL_T2 = designed - 20 dB");
        tputThresholdPct = Num("model.tput_threshold_pct", 80, "[ASM] tput_exceed_s: throughput >= 80% of planned capacity");
        capThresholdPct = Num("model.cap_threshold_pct", 90, "[ASM] cap_exceed_s: capacity < 90% of planned capacity");
        alarmHystDb = Num("model.alarm_hyst_db", 2.0, "[ASM] RSL/MSE threshold alarms clear 2 dB inside the threshold");
        nmsClearPollS = Num("model.nms_clear_on_poll", 1, "[ASM] lost_contact clears at the next successful poll");
        if (!legacy)
        {
            ResolveTB(); // [TB]
        }
    }

    // realism v1 (0.7a): the nested STATE / duration model of every background and scheduled key
    void ResolveAlarmStates()
    {
        std::set<std::string> keys;
        for (const auto& kv : alarmRate)
        {
            keys.insert(kv.first);
        }
        for (const auto& op : schedOps)
        {
            keys.insert(op.key);
        }
        const JVal* dk = Find("alarms.duration_s_by_key");
        int n = 0;
        for (const auto& k : keys)
        {
            const JVal* v = dk ? dk->Get(k) : nullptr; // direct lookup: a key may contain '.'
            if (!v || v->t != JVal::OBJ)
            {
                continue;
            }
            const JVal* se = v->Get("share_event");
            const JVal* sc = v->Get("share_cleared");
            const JVal* so = v->Get("share_open");
            AlarmStateModel m;
            m.pEvent = (se && se->IsNum()) ? std::max(0.0, se->Num()) : 0.0;
            m.pCleared = (sc && sc->IsNum()) ? std::max(0.0, sc->Num()) : 0.0;
            m.pOpen = (so && so->IsNum()) ? std::max(0.0, so->Num()) : 0.0;
            if (m.pEvent + m.pCleared + m.pOpen <= 0)
            {
                continue; // flat (old) schema: the top-level quantiles in alarmDur keep their meaning
            }
            m.cleared = Quant::FromJson(v->Get("cleared"));
            alarmState[k] = m;
            ++n;
        }
        if (n > 0)
        {
            Rec("alarms.duration_s_by_key", "calib", "nested share_event/cleared/open + cleared quantiles (realism v1)",
                std::to_string(n) + " keys");
        }
        else
        {
            Rec("alarms.duration_s_by_key", "fallback",
                "[ASM] no nested state model: nuisance alarms keep the flat duration (EVENT when absent)", "{}");
        }
    }

    std::string ManifestJson() const
    {
        std::ostringstream os;
        os << "{\"file\":\"" << JsonEsc(file) << "\",\"population\":\"" << JsonEsc(population)
           << "\",\"loaded\":" << (loaded ? "true" : "false") << ",\"used_fallbacks\":[";
        bool first = true;
        for (auto& r : records)
        {
            if (r.origin != "fallback")
            {
                continue;
            }
            os << (first ? "" : ",") << "{\"key\":\"" << JsonEsc(r.key) << "\",\"source\":\"" << JsonEsc(r.source)
               << "\",\"value\":\"" << JsonEsc(r.value) << "\"}";
            first = false;
        }
        os << "],\"from_calib\":[";
        first = true;
        for (auto& r : records)
        {
            if (r.origin != "calib")
            {
                continue;
            }
            os << (first ? "" : ",") << "\"" << JsonEsc(r.key) << "\"";
            first = false;
        }
        os << "]}";
        return os.str();
    }
};

// ------------------------------------------------------------------------------------------
// Topology.  Accepts links[] as {from,to,...} (generator) or {a,b} (other sets),
// plus devices[].linked_ids; missing optional fields are filled (calibration or fallback) and the
// filled values are written back to links.csv / nodes.csv.
// ------------------------------------------------------------------------------------------
static int BitsOfProfile(int p)
{
    static const int bits[13] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 12};
    return bits[std::max(0, std::min(12, p))];
}

struct Ne
{
    int id = 0;
    std::string name, ip, role, mgmtGroup, powerGroup, deviceType;
    double lat = 0, lon = 0;
    bool hasLatLon = false;
    int father = -1;      // index
    bool fatherGiven = false;
    bool oobFather = false; // Phase 1 6.2: topology dcn_oob_father (realism builder): father over the out-of-band DCN
    bool hasGen = false;
    int nIdu = 1;
    bool isCore = false;
    int core = -1;        // index of the core this site's service paths terminate at
    std::vector<int> links;
    std::vector<int> children;
    int depth = 0;
    int treeLink = -1;    // link toward father (-1: father reached over the out-of-band DCN)
    int subtreeSize = 1;
    std::vector<std::string> filled;
};

struct Lk
{
    int a = -1, b = -1; // NE indices, ne[a].id < ne[b].id
    std::string id;
    std::string type = "radio";
    bool isRadio = true;
    bool backup = false;
    std::string protection;
    double distKm = 0, freqMhz = 0, bwMhz = 0, designedRsl = 0, txPower = 0, rxThr = 0, capMbps = 0, fsplDb = 0;
    int nCar = 1;
    int nActive = 1;
    bool xpic = false;
    int maxProfile = 10;
    std::vector<double> ladder; // bitrate per carrier per profile 0..maxProfile
    std::vector<double> mseReq; // required MSE per profile
    double mseNom = -42, xpiNom = 32;
    bool atpc = false;
    std::string acmMode; // [TC] 3.1 configured MRMC mode (Adaptive | Fixed | Regular); empty = Adaptive (first-model)
    bool acmFixed = false; // [TC] 3.1 Fixed or Regular script: the carrier never shifts profile
    int weight = 1000;
    int cdBase = -1;
    std::vector<std::string> filled;
    // raw optional inputs (NaN = absent)
    double inDist = NAN, inFreq = NAN, inBw = NAN, inRsl = NAN, inTx = NAN, inThr = NAN, inCap = NAN, inFspl = NAN;
    int inNCar = -1;
    int inXpic = -1;
    // Phase 1 (4.3, 4.8): device type at end a / b (topology device_type_from/to, else the node's type, else
    // the device_profiles draw); empty under --legacy=1
    std::string inDtA, inDtB, dtA, dtB;
};

struct Topo
{
    std::string file;
    std::string metaName, metaSet;
    std::vector<Ne> ne;
    std::vector<Lk> lk;
    std::map<int, int> idx; // NE id -> index
    std::map<std::pair<int, int>, int> linkOf; // (index lo, index hi) -> link
    std::vector<int> cores;
    std::vector<int> order; // NEs sorted by tree depth (cores first)
    std::vector<std::string> notes;
    // Phase 1 counters (manifest realism.device_profiles)
    int devDrawn = 0, devGiven = 0, devCfgDrawn = 0, devCarOverPorts = 0, devBwTrunkFixed = 0, devNodesFilled = 0;
    int oobFathers = 0; // Phase 1 6.2
    std::map<std::string, int> devProxy;

    int LinkBetween(int i, int j) const
    {
        auto it = linkOf.find({std::min(i, j), std::max(i, j)});
        return it == linkOf.end() ? -1 : it->second;
    }

    int NeIndex(int id) const
    {
        auto it = idx.find(id);
        return it == idx.end() ? -1 : it->second;
    }

    // all NE indices in the management subtree rooted at r (r included)
    std::vector<int> Subtree(int r) const
    {
        std::vector<int> out;
        std::vector<int> st{r};
        while (!st.empty())
        {
            int x = st.back();
            st.pop_back();
            out.push_back(x);
            for (int c : ne[x].children)
            {
                st.push_back(c);
            }
        }
        return out;
    }

    // if link l is a management-tree edge return the child endpoint, else -1
    int TreeChild(int l) const
    {
        const Lk& L = lk[l];
        if (ne[L.a].father == L.b && ne[L.a].treeLink == l)
        {
            return L.a;
        }
        if (ne[L.b].father == L.a && ne[L.b].treeLink == l)
        {
            return L.b;
        }
        return -1;
    }
};

// Phase 1 helpers ------------------------------------------------------------------------------------
static std::string PickShare(const std::vector<std::pair<std::string, double>>& v, double u)
{
    double tot = 0;
    for (const auto& p : v)
    {
        tot += p.second;
    }
    double acc = 0;
    for (const auto& p : v)
    {
        acc += p.second / std::max(1e-12, tot);
        if (u <= acc)
        {
            return p.first;
        }
    }
    return v.empty() ? std::string() : v.back().first;
}

// "IP20G", "IP-20G", "ip 20g" -> "IP-20G"; types of another vendor -> Ceragon behavioural proxy (4.8):
// V2TRUNK (split-mount trunk radio) as IP-20N, V2ACCESS as IP-20G
static std::string DevNorm(const std::string& s, Topo& T)
{
    if (s.empty())
    {
        return s;
    }
    if (s.find("V2TRUNK") != std::string::npos || s.find("V2ACCESS") != std::string::npos)
    {
        std::string p = s.find("V2TRUNK") != std::string::npos ? "IP-20N" : "IP-20G";
        ++T.devProxy[(s.find("V2TRUNK") != std::string::npos ? "V2TRUNK->" : "V2ACCESS->") + p];
        return p;
    }
    std::string d;
    for (char c : s)
    {
        if (c != '-' && c != ' ')
        {
            d += static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        }
    }
    if (d.size() > 2 && d[0] == 'I' && d[1] == 'P')
    {
        return "IP-" + d.substr(2);
    }
    return s;
}

static int DevPorts(const Calib& C, const std::string& dt)
{
    auto it = C.devPorts.find(dt);
    return it == C.devPorts.end() ? 8 : it->second;
}

// One radio link (index l): end device types, then the joint draw of the attributes the topology does not give
// (carriers / XPIC / protection, frequency, bandwidth, TX power).  Values are written into the link's in*
// fields, so the original code below takes them as given.  Returns the drawn max profile or -1.
// Rules: carriers never exceed the radio ports of either end device (4.3; carriers given by the topology are never
// cut: such a link is counted in devCarOverPorts); 1+1 only where the device's real configs have it (IP-20G/N);
// no multi-carrier non-leaf link at <= 14 MHz (4.4).  Own stream RK_DEVICE.
static int DeviceDraw(Topo& T, int l, const Calib& C, uint64_t seed)
{
    Lk& L = T.lk[l];
    const Ne& A = T.ne[L.a];
    const Ne& B = T.ne[L.b];
    Rng r(HashSeed(seed, RK_DEVICE, static_cast<uint64_t>(A.id), static_cast<uint64_t>(B.id)));
    double v[8];
    for (double& x : v)
    {
        x = r.U();
    }
    std::string ta = DevNorm(L.inDtA, T), tb = DevNorm(L.inDtB, T);
    if (ta.empty())
    {
        ta = DevNorm(A.deviceType, T);
    }
    if (tb.empty())
    {
        tb = DevNorm(B.deviceType, T);
    }
    // 4.8 + 4.3: an V2ACCESS end with more carriers than an IP-20G has radio ports (2) takes the IP-20N proxy, so a
    // real carrier is never cut and no port is invented (recorded as its own proxy rule)
    for (int e = 0; e < 2; ++e)
    {
        const std::string& raw = e == 0 ? L.inDtA : L.inDtB;
        std::string& t = e == 0 ? ta : tb;
        if (raw.find("V2ACCESS") != std::string::npos && L.inNCar > DevPorts(C, t))
        {
            --T.devProxy["V2ACCESS->IP-20G"];
            ++T.devProxy["V2ACCESS(carriers>2)->IP-20N"];
            t = "IP-20N";
        }
    }
    const bool p11Given = L.protection == "1+1";
    auto cfgOk = [&](const Calib::DevCfg& g) {
        return (L.inNCar <= 0 || g.nCar == std::min(8, L.inNCar)) && (L.inXpic < 0 || g.xpic == (L.inXpic == 1)) &&
               (!p11Given || g.p11) && (L.protection.empty() || p11Given || !g.p11);
    };
    if (ta.empty() && tb.empty())
    {
        // 4.1/4.2: device from the operator mix, weighted by how well it matches the given attributes
        std::vector<std::pair<std::string, double>> w;
        for (const auto& s : C.devShare)
        {
            auto it = C.devProf.find(s.first);
            double m = 0;
            if (it != C.devProf.end())
            {
                for (const auto& g : it->second.config)
                {
                    m += cfgOk(g) ? g.w : 0;
                }
            }
            if (m > 0)
            {
                w.emplace_back(s.first, s.second * m);
            }
        }
        if (w.empty()) // no real config matches: any type with enough radio ports (carriers are never cut)
        {
            for (const auto& s : C.devShare)
            {
                if (DevPorts(C, s.first) >= std::max(1, L.inNCar))
                {
                    w.push_back(s);
                }
            }
        }
        ta = w.empty() ? std::string("IP-20N") : PickShare(w, v[0]);
        auto f = C.devFar.find(ta);
        tb = (f == C.devFar.end() || f->second.empty()) ? ta : PickShare(f->second, v[1]);
        ++T.devDrawn;
    }
    else
    {
        if (ta.empty())
        {
            ta = tb;
        }
        if (tb.empty())
        {
            tb = ta;
        }
        ++T.devGiven;
    }
    L.dtA = ta;
    L.dtB = tb;
    auto pit = C.devProf.find(ta);
    if (pit == C.devProf.end())
    {
        pit = C.devProf.find(tb);
    }
    const int ports = std::min(DevPorts(C, ta), DevPorts(C, tb));
    const bool leaf = A.links.size() <= 1 || B.links.size() <= 1;
    const std::string pos = leaf ? "leaf" : "trunk";
    if (pit == C.devProf.end())
    {
        if (L.inNCar > ports)
        {
            ++T.devCarOverPorts;
        }
        return -1;
    }
    const Calib::DevProfile& P = pit->second;
    // group type: carriers, XPIC, protection (only what the topology leaves open)
    if (L.inNCar <= 0 || L.inXpic < 0 || L.protection.empty())
    {
        double tot = 0;
        for (const auto& g : P.config)
        {
            tot += (cfgOk(g) && g.nCar <= ports) ? g.w : 0;
        }
        if (tot > 0)
        {
            double acc = 0, u = v[2] * tot;
            for (const auto& g : P.config)
            {
                if (!(cfgOk(g) && g.nCar <= ports))
                {
                    continue;
                }
                acc += g.w;
                if (u <= acc)
                {
                    if (L.inNCar <= 0)
                    {
                        L.inNCar = g.nCar;
                        L.filled.push_back("n_carriers");
                    }
                    if (L.inXpic < 0)
                    {
                        L.inXpic = g.xpic ? 1 : 0;
                        L.filled.push_back("xpic");
                    }
                    if (L.protection.empty())
                    {
                        L.protection = g.p11 ? "1+1" : (g.nCar >= 2 ? std::to_string(g.nCar) + "+0" : "1+0");
                        L.filled.push_back("protection");
                    }
                    ++T.devCfgDrawn;
                    break;
                }
            }
        }
    }
    if (L.inNCar > ports)
    {
        ++T.devCarOverPorts; // given by the topology: real carriers are never cut (4.3)
    }
    // band by (leaf class, length class), frequency = the median real frequency of that band
    if (std::isnan(L.inFreq))
    {
        std::string cls = pos + "|" + (L.distKm <= C.devLenSplitKm ? "short" : "long");
        const Hist* h = nullptr;
        for (const std::string& k : {cls, pos + "|short", pos + "|long", std::string(leaf ? "trunk" : "leaf") + "|" +
                                          (L.distKm <= C.devLenSplitKm ? "short" : "long")})
        {
            auto it = P.freqByClass.find(k);
            if (it != P.freqByClass.end() && it->second.Ok())
            {
                h = &it->second;
                break;
            }
        }
        if (h)
        {
            int band = static_cast<int>(std::lround(h->Sample(v[3])));
            auto bc = P.bandCenter.find(band);
            L.inFreq = bc != P.bandCenter.end() ? bc->second : band;
            L.filled.push_back("freq_mhz");
        }
    }
    // bandwidth by (single|multi carrier, position); 4.4: no multi-carrier non-leaf link at <= 14 MHz
    if (std::isnan(L.inBw))
    {
        const int nc = std::max(1, L.inNCar);
        std::string k = std::string(nc >= 2 ? "multi" : "single") + "|" + pos;
        const Hist* h = nullptr;
        for (const std::string& kk : {k, std::string(nc >= 2 ? "multi" : "single") + "|" + (leaf ? "trunk" : "leaf"),
                                      std::string(nc >= 2 ? "single" : "multi") + "|" + pos})
        {
            auto it = P.bwBy.find(kk);
            if (it != P.bwBy.end() && it->second.Ok())
            {
                h = &it->second;
                break;
            }
        }
        if (h)
        {
            Hist hh = *h;
            if (nc >= 2 && !leaf)
            {
                Hist f;
                for (const auto& kv : hh.kv)
                {
                    if (kv.first > 14.0)
                    {
                        f.kv.push_back(kv);
                    }
                }
                if (f.kv.size() != hh.kv.size())
                {
                    ++T.devBwTrunkFixed;
                }
                hh = f.Ok() ? f : Hist::From({{28.0, 1.0}});
            }
            L.inBw = hh.Sample(v[4]);
            L.filled.push_back("bandwidth_mhz");
        }
    }
    if (std::isnan(L.inTx) && P.tx.Ok())
    {
        L.inTx = P.tx.At(v[5]);
        L.filled.push_back("tx_power_dbm");
    }
    auto mp = P.maxProf.find(pos);
    if (mp == P.maxProf.end() || !mp->second.Ok())
    {
        mp = P.maxProf.find(leaf ? "trunk" : "leaf");
    }
    if (mp != P.maxProf.end() && mp->second.Ok())
    {
        return static_cast<int>(std::lround(mp->second.Sample(v[6])));
    }
    return -1;
}

// [TC] 3.1 / 3.2 configured ACM mode and ATPC per radio link ------------------------------------------------
// One draw per link from its own appended streams (RK_TC_ACM, RK_TC_ATPC; seed and the two NE ids only, never the
// faults or the background), by the device type of end A (else end B), so the make_cases probe (no background)
// sees the configuration of the case run.  !legacy only; --realismSkip=3.1 / 3.2 restore the earlier draw.
static std::string TcDev(const Topo& T, const Lk& L)
{
    const std::string& s = !L.dtA.empty() ? L.dtA
                           : !T.ne[L.a].deviceType.empty() ? T.ne[L.a].deviceType
                           : !L.dtB.empty() ? L.dtB : T.ne[L.b].deviceType;
    if (s.find("V2TRUNK") != std::string::npos)
    {
        return "IP-20N"; // 4.8 behavioural proxies (no DevNorm here: it counts proxies for the manifest)
    }
    if (s.find("V2ACCESS") != std::string::npos)
    {
        return "IP-20G";
    }
    std::string d;
    for (char ch : s)
    {
        if (ch != '-' && ch != ' ')
        {
            d += static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
        }
    }
    return (d.size() > 2 && d[0] == 'I' && d[1] == 'P') ? "IP-" + d.substr(2) : s;
}

static void TcLinkConfig(Topo& T, int l, const Calib& C, uint64_t seed)
{
    Lk& L = T.lk[l];
    if (C.legacy || !L.isRadio)
    {
        return;
    }
    const std::string dev = TcDev(T, L);
    const uint64_t ia = static_cast<uint64_t>(T.ne[L.a].id), ib = static_cast<uint64_t>(T.ne[L.b].id);
    if (RealismOn("3.1") && !C.tcAcmMode.empty())
    {
        auto it = C.tcAcmMode.find(dev);
        if (it == C.tcAcmMode.end())
        {
            it = C.tcAcmMode.find("default");
        }
        if (it != C.tcAcmMode.end() && !it->second.empty())
        {
            Rng r(HashSeed(seed, RK_TC_ACM, ia, ib));
            L.acmMode = PickShare(it->second, r.U());
            L.acmFixed = L.acmMode == "Fixed" || L.acmMode == "Regular";
        }
    }
    if (RealismOn("3.2") && !C.tcAtpcShare.empty())
    {
        auto it = C.tcAtpcShare.find(dev);
        if (it == C.tcAtpcShare.end())
        {
            it = C.tcAtpcShare.find("default");
        }
        const double p = it != C.tcAtpcShare.end() ? it->second : C.atpcShare;
        Rng r(HashSeed(seed, RK_TC_ATPC, ia, ib));
        L.atpc = r.U() < p;
    }
}

static void LoadTopology(Topo& T, const std::string& path, Calib& C, uint64_t seed)
{
    T.file = path;
    JVal root = LoadJsonFile(path);
    const JVal* devs = root.Get("devices");
    if (!devs || devs->t != JVal::ARR || devs->a.empty())
    {
        Die("topology " + path + ": no devices[]");
    }
    if (const JVal* m = root.Get("meta"))
    {
        if (const JVal* v = m->Get("name"))
        {
            T.metaName = v->Str();
        }
        if (const JVal* v = m->Get("set"))
        {
            T.metaSet = v->Str();
        }
    }
    std::vector<std::vector<int>> linkedIds;
    std::vector<int> fatherId;
    for (const JVal& d : devs->a)
    {
        const JVal* idv = d.Get("id");
        if (!idv || !idv->IsNum())
        {
            Die("topology: device without numeric id");
        }
        Ne n;
        n.id = static_cast<int>(idv->Num());
        if (T.idx.count(n.id))
        {
            Die("topology: duplicate device id " + std::to_string(n.id));
        }
        char nm[32];
        std::snprintf(nm, sizeof(nm), "S%04d", n.id);
        n.name = d.Get("name") ? d.Get("name")->Str(nm) : nm;
        if (d.Get("lat") && d.Get("lon") && d.Get("lat")->IsNum() && d.Get("lon")->IsNum())
        {
            n.lat = d.Get("lat")->Num();
            n.lon = d.Get("lon")->Num();
            n.hasLatLon = true;
        }
        n.role = d.Get("role") ? d.Get("role")->Str() : "";
        n.mgmtGroup = d.Get("mgmt_group") ? d.Get("mgmt_group")->Str() : "";
        n.powerGroup = d.Get("power_group") ? d.Get("power_group")->Str() : "";
        n.ip = d.Get("ip") ? d.Get("ip")->Str() : "";
        n.deviceType = d.Get("device_type") ? d.Get("device_type")->Str() : "";
        n.hasGen = d.Get("has_generator") ? d.Get("has_generator")->Bool() : false;
        if (!d.Get("has_generator"))
        {
            n.filled.push_back("has_generator");
        }
        n.nIdu = d.Get("n_idu") ? static_cast<int>(d.Get("n_idu")->Num(1)) : 1;
        n.oobFather = d.Get("dcn_oob_father") ? d.Get("dcn_oob_father")->Bool() : false;
        int fid = INT32_MIN;
        if (const JVal* f = d.Get("father_id"); f && f->IsNum())
        {
            fid = static_cast<int>(f->Num());
        }
        fatherId.push_back(fid);
        std::vector<int> li;
        if (const JVal* l = d.Get("linked_ids"); l && l->t == JVal::ARR)
        {
            for (auto& e : l->a)
            {
                if (e.IsNum())
                {
                    li.push_back(static_cast<int>(e.Num()));
                }
            }
        }
        linkedIds.push_back(li);
        T.idx[n.id] = static_cast<int>(T.ne.size());
        T.ne.push_back(n);
    }

    auto addLink = [&](int idA, int idB, const JVal* attrs) -> int {
        int ia = T.NeIndex(idA), ib = T.NeIndex(idB);
        if (ia < 0 || ib < 0)
        {
            Warn("topology: link " + std::to_string(idA) + "-" + std::to_string(idB) + " references unknown device; skipped");
            return -1;
        }
        if (ia == ib)
        {
            return -1;
        }
        if (T.ne[ia].id > T.ne[ib].id)
        {
            std::swap(ia, ib);
        }
        auto key = std::make_pair(std::min(ia, ib), std::max(ia, ib));
        if (T.linkOf.count(key))
        {
            return T.linkOf[key];
        }
        Lk L;
        L.a = ia;
        L.b = ib;
        L.id = std::to_string(T.ne[ia].id) + "-" + std::to_string(T.ne[ib].id);
        if (attrs)
        {
            // Phase 1 (4.3/4.8): per link-end device type of the realism builder (from/to = idA/idB)
            std::string df = attrs->Get("device_type_from") ? attrs->Get("device_type_from")->Str() : "";
            std::string dt = attrs->Get("device_type_to") ? attrs->Get("device_type_to")->Str() : "";
            const bool sw = T.ne[ia].id != idA;
            L.inDtA = sw ? dt : df;
            L.inDtB = sw ? df : dt;
            auto num = [&](const char* k) -> double {
                const JVal* v = attrs->Get(k);
                return (v && v->IsNum()) ? v->Num() : NAN;
            };
            std::string ty = attrs->Get("type") ? attrs->Get("type")->Str() : "radio";
            if (ty == "wired" || ty == "leased")
            {
                L.type = ty;
                L.isRadio = false;
            }
            else
            {
                L.type = "radio";
                L.backup = (ty == "backup");
                if (ty != "radio" && ty != "primary" && ty != "backup" && !ty.empty())
                {
                    T.notes.push_back("link " + L.id + ": unknown type '" + ty + "' treated as radio");
                }
            }
            L.inDist = num("distance_km");
            L.inFreq = num("freq_mhz");
            if (std::isnan(L.inFreq) && !std::isnan(num("band_freq_ghz")))
            {
                L.inFreq = num("band_freq_ghz") * 1000.0;
            }
            L.inBw = num("bandwidth_mhz");
            L.inRsl = num("designed_rsl_dbm");
            L.inTx = num("tx_power_dbm");
            L.inThr = num("rx_threshold_dbm");
            L.inCap = num("capacity_mbps");
            L.inFspl = num("fspl_db");
            if (!std::isnan(num("n_carriers")))
            {
                L.inNCar = static_cast<int>(num("n_carriers"));
            }
            if (const JVal* x = attrs->Get("xpic"); x && x->t != JVal::NUL)
            {
                L.inXpic = x->Bool() ? 1 : 0;
            }
            if (const JVal* p = attrs->Get("protection"); p && p->t == JVal::STR)
            {
                L.protection = p->s;
            }
        }
        int li = static_cast<int>(T.lk.size());
        T.linkOf[key] = li;
        T.lk.push_back(L);
        return li;
    };

    int nFromTo = 0, nAB = 0, nLinked = 0;
    if (const JVal* links = root.Get("links"); links && links->t == JVal::ARR)
    {
        for (const JVal& e : links->a)
        {
            const JVal* f = e.Get("from");
            const JVal* t = e.Get("to");
            if (f && t && f->IsNum() && t->IsNum())
            {
                if (addLink(static_cast<int>(f->Num()), static_cast<int>(t->Num()), &e) >= 0)
                {
                    ++nFromTo;
                }
                continue;
            }
            const JVal* a = e.Get("a");
            const JVal* b = e.Get("b");
            if (a && b && a->IsNum() && b->IsNum())
            {
                if (addLink(static_cast<int>(a->Num()), static_cast<int>(b->Num()), &e) >= 0)
                {
                    ++nAB;
                }
                continue;
            }
            Warn("topology: link entry without {from,to} or {a,b}; skipped");
        }
    }
    size_t before = T.lk.size();
    for (size_t i = 0; i < T.ne.size(); ++i)
    {
        for (int other : linkedIds[i])
        {
            addLink(T.ne[i].id, other, nullptr);
        }
    }
    nLinked = static_cast<int>(T.lk.size() - before);
    if (T.lk.empty())
    {
        Die("topology " + path + ": 0 hops loaded (links[] {from,to}|{a,b} and linked_ids all empty)");
    }
    T.notes.push_back("links from {from,to}: " + std::to_string(nFromTo) + ", from {a,b}: " + std::to_string(nAB) +
                      ", added from linked_ids only: " + std::to_string(nLinked));
    for (size_t l = 0; l < T.lk.size(); ++l)
    {
        T.ne[T.lk[l].a].links.push_back(static_cast<int>(l));
        T.ne[T.lk[l].b].links.push_back(static_cast<int>(l));
    }

    // ---- cores
    auto pushCore = [&](int id) {
        int i = T.NeIndex(id);
        if (i >= 0 && !T.ne[i].isCore)
        {
            T.ne[i].isCore = true;
            T.cores.push_back(i);
        }
    };
    if (const JVal* m = root.Get("meta"))
    {
        if (const JVal* c = m->Get("core_ids"); c && c->t == JVal::ARR)
        {
            for (auto& e : c->a)
            {
                pushCore(static_cast<int>(e.Num(-1)));
            }
        }
        if (T.cores.empty())
        {
            const JVal* h = m->Get("backbone_hub_order");
            if (!h || h->t != JVal::ARR || h->a.empty())
            {
                h = m->Get("hub_ids");
            }
            if (h && h->t == JVal::ARR && !h->a.empty())
            {
                pushCore(static_cast<int>(h->a[0].Num(-1)));
                T.notes.push_back("core = first of meta.backbone_hub_order/hub_ids");
            }
        }
    }
    // role=core is a fallback only: in generator_real and in sets made from real networks it marks
    // the whole 2-edge-connected ring core, not the single core listed in meta.core_ids.
    // --legacy=1 (first-model): every role=core node is a core, in addition to meta.core_ids.
    const bool coreAll = C.legacy;
    for (size_t i = 0; (coreAll || T.cores.empty()) && i < T.ne.size(); ++i)
    {
        if (T.ne[i].role == "core")
        {
            pushCore(T.ne[i].id);
        }
    }
    if (T.cores.empty())
    {
        int best = 0;
        for (size_t i = 1; i < T.ne.size(); ++i)
        {
            if (T.ne[i].links.size() > T.ne[best].links.size() ||
                (T.ne[i].links.size() == T.ne[best].links.size() && T.ne[i].id < T.ne[best].id))
            {
                best = static_cast<int>(i);
            }
        }
        pushCore(T.ne[best].id);
        T.notes.push_back("core = highest-degree device (no meta.core_ids)");
    }

    // ---- management (DCN) tree: father_id where given, else BFS from the cores (FIFO, neighbours by id)
    const int N = static_cast<int>(T.ne.size());
    std::vector<int> bfsFather(N, -1), bfsDist(N, -1), bfsCore(N, -1);
    {
        std::deque<int> q;
        std::vector<int> cs = T.cores;
        std::sort(cs.begin(), cs.end(), [&](int x, int y) { return T.ne[x].id < T.ne[y].id; });
        for (int c : cs)
        {
            bfsDist[c] = 0;
            bfsCore[c] = c;
            q.push_back(c);
        }
        while (!q.empty())
        {
            int x = q.front();
            q.pop_front();
            std::vector<int> nb;
            for (int l : T.ne[x].links)
            {
                nb.push_back(T.lk[l].a == x ? T.lk[l].b : T.lk[l].a);
            }
            std::sort(nb.begin(), nb.end(), [&](int p, int r) { return T.ne[p].id < T.ne[r].id; });
            for (int y : nb)
            {
                if (bfsDist[y] < 0)
                {
                    bfsDist[y] = bfsDist[x] + 1;
                    bfsFather[y] = x;
                    bfsCore[y] = bfsCore[x];
                    q.push_back(y);
                }
            }
        }
    }
    int nGiven = 0, nComputed = 0, nIsolated = 0;
    for (int i = 0; i < N; ++i)
    {
        if (T.ne[i].isCore)
        {
            T.ne[i].father = -1;
            continue;
        }
        int fi = fatherId[i] != INT32_MIN ? T.NeIndex(fatherId[i]) : -1;
        if (fi >= 0 && fi != i)
        {
            T.ne[i].father = fi;
            T.ne[i].fatherGiven = true;
            ++nGiven;
        }
        else
        {
            T.ne[i].father = bfsFather[i];
            if (bfsFather[i] < 0)
            {
                ++nIsolated;
            }
            ++nComputed;
            T.ne[i].filled.push_back("father_id");
        }
    }
    // cycle / dangling guard: every father chain must reach a core
    for (int i = 0; i < N; ++i)
    {
        int x = i, steps = 0;
        while (x >= 0 && !T.ne[x].isCore && steps <= N)
        {
            x = T.ne[x].father;
            ++steps;
        }
        if (x < 0 || steps > N)
        {
            if (T.ne[i].fatherGiven)
            {
                T.notes.push_back("father chain of " + std::to_string(T.ne[i].id) + " does not reach a core: BFS father used");
                T.ne[i].father = bfsFather[i];
                T.ne[i].fatherGiven = false;
            }
        }
    }
    if (nIsolated)
    {
        T.notes.push_back(std::to_string(nIsolated) + " devices are not connected to any core (always management-dark)");
    }
    T.notes.push_back("father_id given: " + std::to_string(nGiven) + ", computed (BFS from cores): " + std::to_string(nComputed));
    for (int i = 0; i < N; ++i)
    {
        int f = T.ne[i].father;
        if (f >= 0)
        {
            T.ne[f].children.push_back(i);
            T.ne[i].treeLink = T.LinkBetween(i, f);
            if (!C.legacy && T.ne[i].oobFather && T.ne[i].fatherGiven)
            {
                // Phase 1 6.2: a DCN gateway reaches its father (the core) over the out-of-band DCN, even where a
                // radio link to it exists: no tree link, so its management does not depend on a radio hop
                T.ne[i].treeLink = -1;
                ++T.oobFathers;
            }
        }
    }
    // depth (tree), order, subtree sizes, assigned core
    std::vector<int> depth(N, -1);
    std::function<int(int)> getDepth = [&](int i) -> int {
        if (depth[i] >= 0)
        {
            return depth[i];
        }
        if (T.ne[i].isCore || T.ne[i].father < 0)
        {
            return depth[i] = 0;
        }
        depth[i] = 0; // guard
        return depth[i] = getDepth(T.ne[i].father) + 1;
    };
    for (int i = 0; i < N; ++i)
    {
        T.ne[i].depth = getDepth(i);
        T.order.push_back(i);
    }
    std::stable_sort(T.order.begin(), T.order.end(), [&](int x, int y) {
        if (T.ne[x].depth != T.ne[y].depth)
        {
            return T.ne[x].depth < T.ne[y].depth;
        }
        return T.ne[x].id < T.ne[y].id;
    });
    for (auto it = T.order.rbegin(); it != T.order.rend(); ++it)
    {
        int f = T.ne[*it].father;
        if (f >= 0)
        {
            T.ne[f].subtreeSize += T.ne[*it].subtreeSize;
        }
    }
    for (int i : T.order)
    {
        if (T.ne[i].isCore)
        {
            T.ne[i].core = i;
        }
        else if (T.ne[i].father >= 0)
        {
            T.ne[i].core = T.ne[T.ne[i].father].core;
        }
        else
        {
            T.ne[i].core = bfsCore[i];
        }
    }

    // ---- per-device optional fields
    for (int i = 0; i < N; ++i)
    {
        Ne& n = T.ne[i];
        if (n.ip.empty())
        {
            n.ip = "10.200." + std::to_string((n.id >> 8) & 255) + "." + std::to_string(n.id & 255);
            n.filled.push_back("ip");
        }
        if (n.role.empty())
        {
            size_t d = n.links.size();
            n.role = n.isCore ? "core" : (d <= 1 ? "leaf" : (d >= 3 ? "hub" : "relay"));
            n.filled.push_back("role");
        }
        if (n.deviceType.empty() && !(!C.legacy && C.devProfOk))
        {
            n.deviceType = "IP-20C"; // [DES] example value
            n.filled.push_back("device_type");
        }
        if (n.mgmtGroup.empty())
        {
            // [ASM] management subnet = branch of the DCN tree below the core
            int x = i;
            while (T.ne[x].father >= 0 && !T.ne[T.ne[x].father].isCore)
            {
                x = T.ne[x].father;
            }
            n.mgmtGroup = "g" + std::to_string(T.ne[x].id);
            n.filled.push_back("mgmt_group");
        }
        if (n.powerGroup.empty())
        {
            // [RPM]-style father group: sites fed by the same father share a power group
            n.powerGroup = "pf" + std::to_string(n.father >= 0 ? T.ne[n.father].id : n.id);
            n.filled.push_back("power_group");
        }
    }

    // ---- link attributes
    const int Lc = static_cast<int>(T.lk.size());
    std::vector<double> fspl(Lc);
    for (int l = 0; l < Lc; ++l)
    {
        Lk& L = T.lk[l];
        Rng r(HashSeed(seed, RK_LINKATTR, static_cast<uint64_t>(T.ne[L.a].id), static_cast<uint64_t>(T.ne[L.b].id)));
        const Ne& A = T.ne[L.a];
        const Ne& B = T.ne[L.b];
        double u[12];
        for (double& x : u)
        {
            x = r.U();
        }
        if (!std::isnan(L.inDist))
        {
            L.distKm = L.inDist;
        }
        else if (A.hasLatLon && B.hasLatLon && HaversineKm(A.lat, A.lon, B.lat, B.lon) > 0.01)
        {
            L.distKm = HaversineKm(A.lat, A.lon, B.lat, B.lon);
            L.filled.push_back("distance_km");
        }
        else
        {
            L.distKm = C.lengthKm.At(u[0]);
            L.filled.push_back("distance_km");
        }
        int devMaxProf = -1;
        if (!C.legacy && C.devProfOk && L.isRadio)
        {
            devMaxProf = DeviceDraw(T, l, C, seed);
        }
        L.freqMhz = !std::isnan(L.inFreq) ? L.inFreq : C.freqHist.Sample(u[1]);
        if (std::isnan(L.inFreq))
        {
            L.filled.push_back("freq_mhz");
        }
        L.bwMhz = !std::isnan(L.inBw) ? L.inBw : C.bwHist.Sample(u[2]);
        if (std::isnan(L.inBw))
        {
            L.filled.push_back("bandwidth_mhz");
        }
        if (!L.isRadio)
        {
            L.nCar = 0;
            L.nActive = 0;
            L.xpic = false;
            L.protection = L.protection.empty() ? "1+0" : L.protection;
            L.capMbps = !std::isnan(L.inCap) ? L.inCap : C.wiredCapMbps;
            if (std::isnan(L.inCap))
            {
                L.filled.push_back("capacity_mbps");
            }
            L.designedRsl = NAN;
            L.txPower = NAN;
            L.rxThr = NAN;
            fspl[l] = 0;
            continue;
        }
        if (L.inNCar > 0)
        {
            L.nCar = std::min(8, L.inNCar);
        }
        else
        {
            L.nCar = std::max(1, static_cast<int>(C.carriersHist.Sample(u[3])));
            L.filled.push_back("n_carriers");
        }
        if (L.protection.empty())
        {
            L.protection = L.nCar >= 2 ? std::to_string(L.nCar) + "+0" : "1+0";
            L.filled.push_back("protection");
        }
        L.nActive = (L.protection == "1+1") ? 1 : L.nCar;
        if (L.inXpic >= 0)
        {
            L.xpic = L.inXpic == 1 && L.nCar >= 2;
        }
        else
        {
            double pm = C.carriersHist.ShareAtLeast(2);
            L.xpic = L.nCar >= 2 && pm > 0 && u[4] < std::min(1.0, C.xpicShare / pm);
            L.filled.push_back("xpic");
        }
        L.txPower = !std::isnan(L.inTx) ? L.inTx : C.tslDbm.At(u[5]);
        if (std::isnan(L.inTx))
        {
            L.filled.push_back("tx_power_dbm");
        }
        L.fsplDb = !std::isnan(L.inFspl)
                       ? L.inFspl
                       : 92.45 + 20 * std::log10(std::max(0.01, L.distKm)) + 20 * std::log10(L.freqMhz / 1000.0);
        fspl[l] = L.fsplDb;
        int mp = static_cast<int>(std::lround(C.maxProfileHist.Sample(u[6])));
        L.maxProfile = std::max(0, std::min(12, devMaxProf >= 0 ? devMaxProf : mp));
        L.mseNom = C.mseNominal.At(u[7]);
        L.xpiNom = C.xpiNominal.At(u[8]);
        L.atpc = u[9] < C.atpcShare;
        TcLinkConfig(T, l, C, seed); // [TC] 3.1 3.2 (after the device draw; u[] draws unchanged)
    }
    if (!C.legacy && C.devProfOk)
    {
        // Phase 1 (4.1/4.3): a site without a device type takes the most common type of its radio link ends;
        // a site without radio links draws one from the operator's device mix
        for (int i = 0; i < N; ++i)
        {
            Ne& n = T.ne[i];
            if (!n.deviceType.empty())
            {
                continue;
            }
            std::map<std::string, int> cnt;
            for (int l : n.links)
            {
                const Lk& L = T.lk[l];
                if (L.isRadio)
                {
                    ++cnt[L.a == i ? L.dtA : L.dtB];
                }
            }
            std::string best;
            int bn = 0;
            for (const auto& kv : cnt)
            {
                if (!kv.first.empty() && kv.second > bn)
                {
                    best = kv.first;
                    bn = kv.second;
                }
            }
            if (best.empty())
            {
                Rng r(HashSeed(seed, RK_DEVICE, static_cast<uint64_t>(n.id), 0, 99));
                best = PickShare(C.devShare, r.U());
            }
            n.deviceType = best;
            n.filled.push_back("device_type");
            ++T.devNodesFilled;
        }
    }
    // designed RSL: given, else calibrated quantile whose rank follows FSPL (higher FSPL -> lower RSL)
    std::vector<int> need;
    for (int l = 0; l < Lc; ++l)
    {
        if (T.lk[l].isRadio && std::isnan(T.lk[l].inRsl))
        {
            need.push_back(l);
        }
    }
    std::vector<int> byFspl = need;
    std::sort(byFspl.begin(), byFspl.end(), [&](int x, int y) { return fspl[x] < fspl[y]; });
    std::map<int, double> rankFrac;
    for (size_t i = 0; i < byFspl.size(); ++i)
    {
        rankFrac[byFspl[i]] = byFspl.size() > 1 ? static_cast<double>(i) / (byFspl.size() - 1) : 0.5;
    }
    for (int l = 0; l < Lc; ++l)
    {
        Lk& L = T.lk[l];
        if (!L.isRadio)
        {
            continue;
        }
        Rng r(HashSeed(seed, RK_LINKATTR, static_cast<uint64_t>(T.ne[L.a].id), static_cast<uint64_t>(T.ne[L.b].id), 7));
        if (!std::isnan(L.inRsl))
        {
            L.designedRsl = L.inRsl;
        }
        else
        {
            double uu = 0.5 * (1.0 - rankFrac[l]) + 0.5 * r.U();
            L.designedRsl = C.rslNominal.At(std::max(0.0, std::min(1.0, uu)));
            L.filled.push_back("designed_rsl_dbm");
        }
        double margin = C.fadeMarginDb;
        if (!C.legacy && C.fadeMarginQ.Ok())
        {
            // P-1 rework: per-link fade margin from the real LOF-onset depth distribution (own stream,
            // so no other draw moves)
            Rng rm(HashSeed(seed, RK_FADE_MARGIN, static_cast<uint64_t>(T.ne[L.a].id), static_cast<uint64_t>(T.ne[L.b].id)));
            margin = C.fadeMarginQ.At(rm.U());
        }
        L.rxThr = !std::isnan(L.inThr) ? L.inThr : L.designedRsl - margin;
        if (std::isnan(L.inThr))
        {
            L.filled.push_back("rx_threshold_dbm");
        }
        // ACM ladder
        L.ladder.assign(L.maxProfile + 1, 0);
        L.mseReq.assign(L.maxProfile + 1, 0);
        for (int p = 0; p <= L.maxProfile; ++p)
        {
            double br = L.bwMhz * BitsOfProfile(p) * C.specEff;
            double req = -(3.0 + 3.0 * BitsOfProfile(p)) - (p == 12 ? 1.0 : 0.0);
            // fix B9: the link's own channel width table (nearest width) before the pooled one
            const std::vector<std::pair<int, double>>* tabp = &C.acmProfiles;
            bool byBw = false;
            if (!C.acmProfilesByBw.empty() && L.bwMhz > 0)
            {
                double bestD = 1e18;
                for (const auto& kv : C.acmProfilesByBw)
                {
                    double d = std::fabs(std::log(kv.first / L.bwMhz));
                    if (d < bestD)
                    {
                        bestD = d;
                        tabp = &kv.second;
                        byBw = true;
                    }
                }
            }
            const auto& tab = *tabp;
            if (!tab.empty())
            {
                // calibrated table: exact profile or nearest lower one scaled by bits
                double bestBr = -1;
                for (size_t k = 0; k < tab.size(); ++k)
                {
                    if (tab[k].first == p)
                    {
                        bestBr = tab[k].second;
                        if (!byBw && k < C.acmMseReq.size() && !std::isnan(C.acmMseReq[k]))
                        {
                            req = C.acmMseReq[k];
                        }
                    }
                }
                if (bestBr < 0)
                {
                    int lo = -1;
                    for (size_t k = 0; k < tab.size(); ++k)
                    {
                        if (tab[k].first < p && (lo < 0 || tab[k].first > tab[lo].first))
                        {
                            lo = static_cast<int>(k);
                        }
                    }
                    bestBr = lo >= 0 ? tab[lo].second * BitsOfProfile(p) / BitsOfProfile(tab[lo].first) : br;
                }
                br = bestBr;
            }
            if (L.xpic && !C.legacy && RealismOn("4.9")) // [TC] 4.9 XPIC capacity penalty (MRMC X vs N scripts)
            {
                br *= 1.0 - std::max(0.0, std::min(0.5, C.tcXpicPen.At(p)));
            }
            // fix B9: an ACM down-shift never raises capacity
            if (p > 0)
            {
                br = std::max(br, L.ladder[p - 1]);
            }
            L.ladder[p] = br;
            L.mseReq[p] = req;
        }
        if (!std::isnan(L.inCap) && L.inCap > 0 && L.ladder[L.maxProfile] > 0)
        {
            double f = L.inCap / (L.nActive * L.ladder[L.maxProfile]);
            for (double& x : L.ladder)
            {
                x *= f;
            }
        }
        else
        {
            L.filled.push_back("capacity_mbps");
        }
        L.capMbps = L.nActive * L.ladder[L.maxProfile];
    }
    for (int l = 0; l < Lc; ++l)
    {
        uint64_t h = HashSeed(seed, 9999, static_cast<uint64_t>(T.ne[T.lk[l].a].id), static_cast<uint64_t>(T.ne[T.lk[l].b].id));
        T.lk[l].weight = 1000 + static_cast<int>(h % 97);
    }
}

// ------------------------------------------------------------------------------------------
// Scenario registry and parser.
//   ID:target[:param=value[;param=value...]]@t0[:t1]   comma separated, seconds from start
//   targets: n | a-b | a-b#k | g:<group>   (g:all = every NE)
// Unknown ids, unknown params, bad enum values, unknown targets are errors (exit 2).
// To add a scenario: add a row here, a footprint case in Engine::Footprint and an effect case in
// Engine::ApplyFault.
// ------------------------------------------------------------------------------------------
enum TargetKind
{
    TK_NODE = 1,
    TK_LINK = 2,
    TK_CARRIER = 4,
    TK_GROUP = 8
};

struct ParamDef
{
    std::string name, def, enums; // enums: "a|b|c" or "" for numeric, "*" for free string
};

struct ScenarioDef
{
    std::string id;
    int targets;
    std::vector<ParamDef> params;
    std::string desc;
};

static const std::vector<ScenarioDef>& Registry()
{
    static const std::vector<ScenarioDef> reg = {
        {"P-1", TK_LINK | TK_CARRIER, {{"depth_db", "40", ""}, {"ramp_s", "120", ""}}, "RF fade on a hop"},
        {"P-2", TK_NODE, {{"silent", "true", "true|false"}, {"dur_s", "", ""}}, "site outage, NE dark"},
        {"P-3", TK_NODE, {{"rate_mbps", "500", ""}}, "aggregation congestion (extra demand toward the site)"},
        {"P-4", TK_LINK, {{"rate_mbps", "1", ""}}, "back-pressure one direction (a->b limited)"},
        {"P-5", TK_LINK | TK_CARRIER, {{"es_share", "0.3", ""}}, "asymmetric errors one direction (received at b)"},
        {"P-6", TK_LINK, {{"backup_extra_db", "20", ""}}, "protection/backup degraded then switch"},
        {"P-7", TK_NODE, {{"dur_s", "", ""}, {"precursor", "", "true|false"}}, "mast power: NE + direct children dark"},
        {"P-9", TK_NODE, {{"loss", "0.05", ""}}, "middle-box drop at a node"},
        {"P-10", TK_NODE, {}, "data plane dropped, control plane up"},
        {"P-11", TK_LINK, {}, "routing black-hole on a hop"},
        {"P-12", TK_LINK, {{"extra_db", "12", ""}}, "unequal parallel paths: one degraded but up"},
        {"P-13", TK_NODE, {{"holdover_s", "600", ""}}, "clock/GPS loss at one NE"},
        {"P-14", TK_NODE,
         {{"kind", "rain", "rain|storm|temp|mains"}, {"radius_km", "10", ""}, {"depth_db", "25", ""}, {"speed_kmh", "30", ""}},
         "environmental field centred on a node"},
        {"P-15", TK_LINK | TK_CARRIER,
         {{"mode", "cochannel", "cochannel|crosspol|self"}, {"mse_rise_db", "15", ""}, {"dir", "ab", "ab|ba|both"}},
         "interference"},
        {"P-16", TK_LINK | TK_CARRIER, {{"extra_db", "10.8", ""}, {"drift", "step", "step|ramp"}},
         "persistent extra attenuation"},
        {"P-17", TK_LINK | TK_CARRIER, {{"mode", "dead", "dead|reboot|pa_off|one_carrier|comm|rx|mix"}},
         "radio unit failure (unit at a facing b)"},
        {"P-18", TK_NODE | TK_GROUP, {{"scope", "ne", "ne|subnet"}, {"group", "", "*"}},
         "management-plane loss, PM backfilled, traffic up"},
        {"P-19", TK_NODE | TK_LINK, {{"kind", "optical", "electrical|optical"}}, "wired port failure"},
        {"N-1", TK_LINK, {}, "DCN tree cut: tree hop down, management lost downstream"},
        {"N-2", TK_LINK, {}, "overlay/flow cut along a tree edge"},
        {"N-4", TK_GROUP | TK_NODE, {{"dur_s", "", ""}, {"precursor", "", "true|false"}}, "power father group dark"},
        {"N-5", TK_LINK, {}, "timing-tree cascade: radio failure -> sync holdover downstream"},
        {"N-6", TK_GROUP,
         {{"period_s", "3600", ""}, {"phase_s", "420", ""}, {"share", "0.1", ""}, {"jitter_s", "12", ""}},
         "scheduled-operation storm (no root cause)"},
        // [TG] realism v2 new categories (not in the legacy profile: Engine::TgCheckFaults rejects them there)
        {"P-26", TK_LINK, {{"dead_s", "40", ""}}, "C1: L3 routing adjacency loss on a radio hop, radio up"},
        {"P-27", TK_NODE, {{"share", "1.0", ""}, {"detect_s", "144", ""}}, "C2: VPN service (BGP/VRF) loss at an aggregation PE"},
        // [TH] realism v2 C3 / C4 (rejected under --legacy=1 and --realismSkip=C3 / C4, see FootprintTH)
        {"P-28", TK_LINK,
         {{"kind", "ais", "ais|los"}, {"mode", "auto", "auto|hit|hold"}, {"hits", "-1", ""}, {"lag_s", "-1", ""},
          {"fanout", "-1", ""}, {"dur_s", "-1", ""}},
         "TDM circuit endpoint fault (attachment circuit at a)"},
        {"P-29", TK_LINK | TK_CARRIER,
         {{"dir", "ab", "ab|ba|both"}, {"mech", "config", "config|burst"}, {"rate", "-1", ""}, {"dwell_s", "-1", ""},
          {"overshoot_db", "-1", ""}, {"es_p", "-1", ""}, {"margin_db", "-1", ""}, {"hyst_db", "-1", ""}},
         "modulation instability (ACM switching storm, no fade or outage)"},
    };
    return reg;
}

static const ScenarioDef* FindScenario(const std::string& id)
{
    for (const auto& d : Registry())
    {
        if (d.id == id)
        {
            return &d;
        }
    }
    return nullptr;
}

struct Cell
{
    double x0, y0, vx, vy, radius, depth;
};

struct Fault
{
    int idx = 0;
    std::string id, spec, targetStr;
    int tk = 0;
    int ne = -1, link = -1, car = -1; // car: 0-based, -1 = all carriers
    int fromNe = -1, toNe = -1;       // target written as from-to
    int dirAB = 0;                    // carrier-direction index of from->to (0: lk.a->lk.b)
    std::string group;
    std::vector<int> groupNes;
    std::map<std::string, std::string> p;
    int64_t t0 = 0, t1 = 0;
    bool t1Given = false;
    bool active = false;
    Rng rng;
    // scenario-specific runtime state
    int backupLink = -1;
    int64_t tSwitch = -1;
    double cx = 0, cy = 0; // centre (local km)
    std::vector<Cell> cells;
    std::vector<int> envNes;
    std::vector<std::pair<int, std::pair<int64_t, int64_t>>> neOutages;
    std::set<int> participants;
    std::vector<int> subtreeNes;
    std::vector<int> pathNes;
    // truth
    std::set<int> rootNe, affNe;
    std::set<int> rootLink, affLink;
    std::vector<std::string> notes;

    double D(const std::string& k) const
    {
        return std::stod(p.at(k));
    }

    const std::string& S(const std::string& k) const
    {
        return p.at(k);
    }
};

static bool IsNumber(const std::string& s)
{
    if (s.empty())
    {
        return false;
    }
    char* e = nullptr;
    std::strtod(s.c_str(), &e);
    return e && *e == 0;
}

static std::vector<Fault> ParseFaults(const std::string& spec, const Topo& T, int64_t simSeconds, uint64_t seed)
{
    std::vector<Fault> out;
    if (Trim(spec).empty())
    {
        return out;
    }
    for (std::string item : Split(spec, ','))
    {
        item = Trim(item);
        if (item.empty())
        {
            continue;
        }
        Fault F;
        F.spec = item;
        size_t at = item.rfind('@');
        if (at == std::string::npos)
        {
            Die("fault '" + item + "': missing @t0");
        }
        std::string left = item.substr(0, at), times = item.substr(at + 1);
        auto tparts = Split(times, ':');
        if (tparts.empty() || tparts.size() > 2 || !IsNumber(tparts[0]) || (tparts.size() == 2 && !IsNumber(tparts[1])))
        {
            Die("fault '" + item + "': bad time '" + times + "' (expected t0[:t1] in seconds)");
        }
        F.t0 = static_cast<int64_t>(std::llround(std::stod(tparts[0])));
        F.t1 = tparts.size() == 2 ? static_cast<int64_t>(std::llround(std::stod(tparts[1]))) : simSeconds;
        F.t1Given = tparts.size() == 2;
        if (F.t0 < 0 || F.t0 >= simSeconds)
        {
            Die("fault '" + item + "': t0 outside the run [0," + std::to_string(simSeconds) + ")");
        }
        if (F.t1 <= F.t0)
        {
            Die("fault '" + item + "': t1 must be > t0");
        }
        size_t c1 = left.find(':');
        if (c1 == std::string::npos)
        {
            Die("fault '" + item + "': expected ID:target");
        }
        F.id = left.substr(0, c1);
        std::string rest = left.substr(c1 + 1);
        const ScenarioDef* def = FindScenario(F.id);
        if (!def)
        {
            if (F.id == "BG")
            {
                Die("fault '" + item + "': BG is not injected through --faults; use --background=1");
            }
            Die("fault '" + item + "': unknown scenario id '" + F.id + "'");
        }
        std::string target, params;
        if (rest.rfind("g:", 0) == 0)
        {
            size_t c2 = rest.find(':', 2);
            target = rest.substr(0, c2);
            params = c2 == std::string::npos ? "" : rest.substr(c2 + 1);
        }
        else
        {
            size_t c2 = rest.find(':');
            target = rest.substr(0, c2);
            params = c2 == std::string::npos ? "" : rest.substr(c2 + 1);
        }
        F.targetStr = target;
        // ---- target
        if (target.rfind("g:", 0) == 0)
        {
            F.tk = TK_GROUP;
            F.group = target.substr(2);
            if (F.group.empty())
            {
                Die("fault '" + item + "': empty group");
            }
        }
        else if (target.find('-') != std::string::npos)
        {
            std::string lt = target;
            size_t hash = lt.find('#');
            if (hash != std::string::npos)
            {
                std::string k = lt.substr(hash + 1);
                if (!IsNumber(k))
                {
                    Die("fault '" + item + "': bad carrier '" + k + "'");
                }
                F.car = std::stoi(k) - 1;
                lt = lt.substr(0, hash);
                F.tk = TK_CARRIER;
            }
            else
            {
                F.tk = TK_LINK;
            }
            auto ab = Split(lt, '-');
            if (ab.size() != 2 || !IsNumber(ab[0]) || !IsNumber(ab[1]))
            {
                Die("fault '" + item + "': bad link target '" + target + "'");
            }
            F.fromNe = T.NeIndex(std::stoi(ab[0]));
            F.toNe = T.NeIndex(std::stoi(ab[1]));
            if (F.fromNe < 0 || F.toNe < 0)
            {
                Die("fault '" + item + "': unknown NE in '" + target + "'");
            }
            F.link = T.LinkBetween(F.fromNe, F.toNe);
            if (F.link < 0)
            {
                Die("fault '" + item + "': no link " + target);
            }
            F.dirAB = (T.lk[F.link].a == F.fromNe) ? 0 : 1;
            if (F.tk == TK_CARRIER && (F.car < 0 || F.car >= T.lk[F.link].nCar))
            {
                Die("fault '" + item + "': link " + T.lk[F.link].id + " has " + std::to_string(T.lk[F.link].nCar) + " carrier(s)");
            }
        }
        else
        {
            if (!IsNumber(target))
            {
                Die("fault '" + item + "': bad target '" + target + "'");
            }
            F.tk = TK_NODE;
            F.ne = T.NeIndex(std::stoi(target));
            if (F.ne < 0)
            {
                Die("fault '" + item + "': unknown NE " + target);
            }
        }
        if (!(def->targets & F.tk))
        {
            Die("fault '" + item + "': target kind not allowed for " + F.id);
        }
        // ---- params
        for (const auto& pd : def->params)
        {
            F.p[pd.name] = pd.def;
        }
        if (!Trim(params).empty())
        {
            for (std::string kv : Split(params, ';'))
            {
                kv = Trim(kv);
                if (kv.empty())
                {
                    continue;
                }
                size_t eq = kv.find('=');
                if (eq == std::string::npos)
                {
                    Die("fault '" + item + "': param '" + kv + "' is not name=value");
                }
                std::string k = Trim(kv.substr(0, eq)), v = Trim(kv.substr(eq + 1));
                const ParamDef* pd = nullptr;
                for (const auto& d : def->params)
                {
                    if (d.name == k)
                    {
                        pd = &d;
                    }
                }
                if (!pd)
                {
                    Die("fault '" + item + "': unknown param '" + k + "' for " + F.id);
                }
                if (pd->enums.empty())
                {
                    if (!IsNumber(v))
                    {
                        Die("fault '" + item + "': param " + k + " must be numeric");
                    }
                }
                else if (pd->enums != "*")
                {
                    bool ok = false;
                    for (auto& e : Split(pd->enums, '|'))
                    {
                        ok = ok || e == v;
                    }
                    if (!ok)
                    {
                        Die("fault '" + item + "': param " + k + " must be one of " + pd->enums);
                    }
                }
                F.p[k] = v;
            }
        }
        for (const char* k : {"dur_s", "precursor"}) // [TE] 6.4/6.5 optional params: unset ones stay out of truth.json
        {
            auto it = F.p.find(k);
            if (it != F.p.end() && it->second.empty())
            {
                F.p.erase(it);
            }
        }
        // ---- group resolution
        if (F.id == "P-18" && F.S("scope") == "subnet")
        {
            if (F.tk == TK_GROUP)
            {
                if (!F.S("group").empty() && F.S("group") != F.group)
                {
                    Die("fault '" + item + "': group param conflicts with g: target");
                }
            }
            else
            {
                F.group = F.S("group").empty() ? T.ne[F.ne].mgmtGroup : F.S("group");
            }
        }
        if (F.id == "P-18" && F.S("scope") == "ne" && F.tk == TK_GROUP)
        {
            Die("fault '" + item + "': P-18 scope=ne needs a node target");
        }
        if (F.id == "N-4" && F.tk == TK_NODE)
        {
            F.group = T.ne[F.ne].powerGroup;
        }
        if (!F.group.empty())
        {
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                const Ne& n = T.ne[i];
                bool m = F.group == "all";
                if (F.id == "N-4")
                {
                    m = m || n.powerGroup == F.group;
                }
                else if (F.id == "P-18")
                {
                    m = m || n.mgmtGroup == F.group;
                }
                else
                {
                    m = m || n.mgmtGroup == F.group || n.powerGroup == F.group;
                }
                if (m)
                {
                    F.groupNes.push_back(static_cast<int>(i));
                }
            }
            if (F.groupNes.empty())
            {
                Die("fault '" + item + "': group '" + F.group + "' has no members");
            }
        }
        if ((F.id == "N-1" || F.id == "N-2") && T.TreeChild(F.link) < 0)
        {
            Die("fault '" + item + "': " + F.id + " target must be a management-tree edge (see nodes.csv father_id)");
        }
        if (F.id == "P-17" && F.S("mode") == "one_carrier" && F.tk != TK_CARRIER)
        {
            F.car = T.lk[F.link].nCar - 1; // last carrier
        }
        F.idx = static_cast<int>(out.size());
        F.rng = Rng(HashSeed(seed, RK_FAULT, static_cast<uint64_t>(F.idx)));
        out.push_back(F);
    }
    return out;
}

// ------------------------------------------------------------------------------------------
// Alarm keys.  Provisional keys (one table, as required) until writer/alarm_catalog.json exists.
// The writer maps these keys to real Insight fields; --alarmCatalog only checks presence.
// ------------------------------------------------------------------------------------------
enum AlarmKey
{
    AK_RADIO_LOF,
    AK_IF_DOWN,
    AK_IF_UP,
    AK_RSL_OOR,
    AK_MSE_EXC,
    AK_XPIC_INV,
    AK_LOST_CONTACT,
    AK_UNIT_COMM,
    AK_POWER_FAIL,
    AK_UNDER_V,
    AK_TEMP,
    AK_SYNC_HOLD,
    AK_PROT_SWITCH,
    AK_ETH_LOC,
    AK_CONFIG_BACKUP,
    AK_CONFIG_CREATED,
    AK_REMOTE_COMM,
    AK_MC_ABC_LOF,
    AK_COUNT
};

// keys of unified_sim/writer/alarm_catalog.json ("types"); catalog scope in brackets
static const char* kAlarmKeys[AK_COUNT] = {
    "radio_lof",             // [radio] 603 Radio loss of frame (per carrier, receiving NE)
    "radio_interface_down",  // [radio] 606 EVENT at LOF raise
    "radio_interface_up",    // [radio] 605 EVENT at LOF clear
    "rsl_out_of_range",      // [radio] 1727 RFU RX level out of range (RSL < RSL_T1)
    "radio_signal_degrade",  // [radio] 604 Radio signal degrade (MSE above threshold)
    "",                      // XPIC loss: no catalog key -> visible only as the XPI sentinel in pm_radio
    "lost_contact",          // [ne] 40000 LOST CONTACT (raised by the NMS after polling)
    "rfu_comm_failure",      // [radio] 1703 RFU communication failure (radio unit dead)
    "unit_power_up",         // [ne] 1769 Unit Performed Power up (EVENT when a powered-off NE returns)
    "power_under_voltage",   // [other] 32000 Under voltage
    "temperature_extreme",   // [ne] 1756 Extreme Temperature
    "sync_holdover",         // [ne] 5012 System Synchronization Reference in Holdover Mode
    "protection_switch",     // [radio] 1006 Radio protection switchover EVENT
    "eth_loss_of_carrier",   // [eth] 401 Loss of Carrier
    "config_backup_started", // [slot] 1150 EVENT (scheduled operation)
    "config_backup_created", // [slot] 1151 EVENT (20 s after started)
    "remote_comm_failure",   // [radio] 1501 Remote communication failure (no frames from the far end)
    "mc_abc_lof",            // [radio_group] 2200 Multi Carrier ABC LOF (all carriers of a multi-carrier link)
};

struct Event
{
    int ne;     // NE index
    int link;   // -1 none
    int car;    // 1-based, 0 none
    int key;
    int64_t raised;
    int64_t cleared = -1;
    bool instant = false; // EVENT state
    std::string keyStr;   // used for background keys outside the table
};

struct AlarmFsm
{
    bool on = false;
    int run = 0;
    int ev = -1;
};

struct PendSec
{
    int slot;
    bool ses, es;
    double bbe;
};

struct RadioAcc
{
    bool anyRx = false, anyTx = false;
    double rslMin = 1e9, rslMax = -1e9, mseMin = 1e9, mseMax = -1e9, xpiMin = 1e9, xpiMax = -1e9;
    int profMin = 99, profMax = -1;
    double brMin = 1e18, brMax = -1;
    int es = 0, ses = 0, uas = 0;
    double bbe = 0;
    int rslEx = 0, rsl2Ex = 0, mseEx = 0, xpiEx = 0;
    double tslMin = 1e9, tslMax = -1e9;
    int tslEx = 0;
    int tbHoldProf = -1;   // [TB] 3.3: profile held before a LOF second of this bin
    double tbHoldBr = -1;  // [TB] 3.3

    void Reset()
    {
        *this = RadioAcc();
    }
};

struct EthAcc
{
    int n = 0;
    double capPeak = 0, capSum = 0, capMin = 1e18, tputPeak = 0, tputSum = 0, utilPeak = 0, utilSum = 0;
    int utilEx = 0, tputEx = 0, capEx = 0;
    double rawSum = 0; // realism v1 (0.6, high fidelity): unclamped per-second throughput summed over the bin

    void Reset()
    {
        *this = EthAcc();
    }
};

struct CD // carrier-direction: link l, carrier k, direction d (0: a->b received at b = side Z; 1: b->a received at a = side A)
{
    int link, car, dir, rxNe, txNe, partner = -1;
    double nominal, pathLoss, txNom, thr, t1, t2, mseThr;
    double tOor = 0;  // P-1 rework: threshold of the RFU RX level out of range alarm (1727)
    double atpcR = 0, atpcBo = 0; // [TC] 3.2 ATPC range usable on this carrier-direction and current TX back-off (dB)
    double t1pm = 0; // P-1 rework: threshold of the RSL_T1 PM counter (absolute, real NMS); t1 stays the alarm threshold
    Rng rng, rngBurst;
    double ws = 0, wf = 0, mn = 0, xn = 0;
    int prof = 0;
    int esLeft = 0;
    double bbePerSec = 0;
    int sesAt = -1;
    // this second
    bool lof = false, prevLof = false, xpiLost = false, ses = false, es = false;
    bool lofFade = false; // LOF caused by attenuation: far TX on, receiving unit alive (orig_state export only)
    double rsl = NAN, mse = 0, xpi = NAN, tsl = NAN, br = 0, bbe = 0, per = 1;
    // G.826 availability pipeline
    bool unavail = false;
    std::vector<PendSec> pend;
    AlarmFsm fLof, fRsl, fMse, fXpi, fUnit;
    RadioAcc acc[2];
    // [TB] 2.2 scintillation, 2.6 noise levels, 2.8u extra SES runs, 3.3 MSE_TH_EXC counter threshold
    Rng rngTb, rngTbUas;
    double tbSc = 0, tbScF = 0, tbScSig = 0, tbMseMul = 1, tbXpiMul = 1, tbMseThrPm = 0, tbLastBr = 0;
    double tbMseThrPmN = 0, tbT1pmN = 0; // [fix] TB 3.4: the counter thresholds before the stuck draw
    bool tbStuckM = false, tbStuckR = false; // [fix] TB 3.4: MSE_TH_EXC / RSL_T1 stuck at this carrier-end
    int tbUasLeft = 0, tbLastProf = 0;
};

struct FadeEvt
{
    int64_t start, dur;
    double depth;
};

struct LinkSt
{
    Rng rngFade;
    std::vector<FadeEvt> fades;
    double bgFade = 0, chronic = 0;
    bool rawUp = true, routeUp = true;
    int cleanRun = 0;
    double cap[2] = {0, 0}, tput[2] = {0, 0}, per[2] = {1, 1};
    double air[2] = {0, 0}; // capacity before the Ethernet limit (ov.capLimit); orig_state export only
    EthAcc acc[2][2]; // [slot][side]
    AlarmFsm fPort[2], fRem[2], fMc[2];
};

enum NeAlarm
{
    NA_SYNC,
    NA_TEMP,
    NA_UV,
    NA_PORT,
    NA_COUNT
};

struct NeSt
{
    Rng rngGap, rngPoll, rngDemand;
    bool prevOff = false;
    int evPower = -1;
    bool fwd = true, reach = true, prevReach = true;
    int64_t unreachSince = -1;
    int pollPhase = 0;
    bool lcOpen = false;
    int lcEv = -1;
    int64_t lcPendingAt = -1;
    int gapLeft = 0;
    bool gap[2] = {false, false};
    int powered[2] = {0, 0};
    AlarmFsm fNe[NA_COUNT];
    int64_t syncSince = -1; // Phase 1 5.6: second the sync reference was lost (clamp of companion times)
    double demZ = 0;
    double baseDown = 0, baseUp = 0;
    std::vector<int> rxCds;
    // P-1 rework: per-site daily-shape exponent (env^k / mean(env^k)), slow drift, core-flow share
    Rng rngShape;
    double shapeK = 1, shapeNorm = 1, shapeShiftH = 0, demS = 0, coreShare = 1;
};

struct Overlay
{
    std::vector<double> cdAtt, cdMseRise, cdEsShare;
    // [fix] the part of cdMseRise written by an alarm-silent fault (P-29), and cdEsShare without the silent
    // faults (P-5, P-29): TaRcfRaiseS counts only the other writers as a scripted way to stop frames
    std::vector<double> cdMseRiseSil, cdEsShareNS;
    std::vector<char> cdTxOff, cdRxDead, cdXpicLost;
    std::vector<char> neOff, neGasp, neMgmtOff, neSync, neTemp, neUV, nePort, neOverlayCut;
    std::vector<double> neLoss, extraDemand;
    std::vector<char> lkBlackhole, lkWiredDown, lkRouteDown;
    std::vector<int> lkPortSide; // bitmask: 1 side A port alarm, 2 side Z
    std::vector<double> capLimit;

    void Size(size_t ncd, size_t nne, size_t nlk)
    {
        cdAtt.assign(ncd, 0);
        cdMseRise.assign(ncd, 0);
        cdEsShare.assign(ncd, 0);
        cdMseRiseSil.assign(ncd, 0);
        cdEsShareNS.assign(ncd, 0);
        cdTxOff.assign(ncd, 0);
        cdRxDead.assign(ncd, 0);
        cdXpicLost.assign(ncd, 0);
        neOff.assign(nne, 0);
        neGasp.assign(nne, 0);
        neMgmtOff.assign(nne, 0);
        neSync.assign(nne, 0);
        neTemp.assign(nne, 0);
        neUV.assign(nne, 0);
        nePort.assign(nne, 0);
        neOverlayCut.assign(nne, 0);
        neLoss.assign(nne, 0);
        extraDemand.assign(nne, 0);
        lkBlackhole.assign(nlk, 0);
        lkWiredDown.assign(nlk, 0);
        lkRouteDown.assign(nlk, 0);
        lkPortSide.assign(nlk, 0);
        capLimit.assign(nlk * 2, 1e18);
    }

    void Reset()
    {
        std::fill(cdAtt.begin(), cdAtt.end(), 0);
        std::fill(cdMseRise.begin(), cdMseRise.end(), 0);
        std::fill(cdEsShare.begin(), cdEsShare.end(), 0);
        std::fill(cdMseRiseSil.begin(), cdMseRiseSil.end(), 0);
        std::fill(cdEsShareNS.begin(), cdEsShareNS.end(), 0);
        std::fill(cdTxOff.begin(), cdTxOff.end(), 0);
        std::fill(cdRxDead.begin(), cdRxDead.end(), 0);
        std::fill(cdXpicLost.begin(), cdXpicLost.end(), 0);
        std::fill(neOff.begin(), neOff.end(), 0);
        std::fill(neGasp.begin(), neGasp.end(), 0);
        std::fill(neMgmtOff.begin(), neMgmtOff.end(), 0);
        std::fill(neSync.begin(), neSync.end(), 0);
        std::fill(neTemp.begin(), neTemp.end(), 0);
        std::fill(neUV.begin(), neUV.end(), 0);
        std::fill(nePort.begin(), nePort.end(), 0);
        std::fill(neOverlayCut.begin(), neOverlayCut.end(), 0);
        std::fill(neLoss.begin(), neLoss.end(), 0);
        std::fill(extraDemand.begin(), extraDemand.end(), 0);
        std::fill(lkBlackhole.begin(), lkBlackhole.end(), 0);
        std::fill(lkWiredDown.begin(), lkWiredDown.end(), 0);
        std::fill(lkRouteDown.begin(), lkRouteDown.end(), 0);
        std::fill(lkPortSide.begin(), lkPortSide.end(), 0);
        std::fill(capLimit.begin(), capLimit.end(), 1e18);
    }
};

struct FlowRec
{
    int site;
    bool down;
    double demand = 0, alloc = 0, delivered = 0;
    std::vector<int> hops;     // ld = link*2 + dir
    std::vector<double> survB; // survival factor before each hop
    double survEnd = 1;
};

struct Config
{
    std::string topo, calib, faults, fidelity = "low", outDir = "mw_out", alarmCatalog, binary;
    double simHours = 6;
    int64_t startEpoch = 1893888000; // 2030-01-06 00:00:00 UTC (Sunday)
    uint64_t seed = 1;
    int background = 0;
    int emit1s = 0;
    int emitOrigState = 0; // 1 = write orig_state/ for unified_sim/writer/orig_alarms.py
    double rateScale = 1000;
    uint32_t pktSize = 1400;
    // P-1 rework (2026-11-05).  legacy=1 reproduces the first model
    // (core flows only, traffic v1, thresholds v1) byte for byte.
    int legacy = 0;
    std::string realismSkip; // [REALISM-SWITCH] comma-separated realism step ids to turn off
    double vpnShare = 0.10; // share of a VPN leaf's demand carried by its VPN (both directions)
    int vpnMinHops = 5;     // VPN destination at least this many hops away (falls back to the farthest)
    int vpnExtra = 1;       // 1 = extra VPNs as in the original simulator (12-38 % of N + bonus), 0 = none
    double tcpShare = 0.8;  // high fidelity: share of flows carried over TCP (rest UDP)
    int realism55ForcedBer = 0; // [TD] 5.5 D7 opt-in: forced / static scenario errors raise Radio excessive BER
    std::string vpnPolicy = "leaf"; // [TG] 6.11: leaf (farthest leaf, default) | hub (spoke -> its aggregation hub)
};

// ------------------------------------------------------------------------------------------
// orig_state export (--emitOrigState=1): the per-second state the original-code layer reads
// (unified_sim/writer/orig_alarms.py).  The export only reads engine
// state: no random draw, no change to Overlay, routing, traffic or event order, so every other
// output file is byte-identical with and without the flag.
// ------------------------------------------------------------------------------------------
struct OrigNeRow // last written ne.csv state of one NE
{
    bool valid = false;
    char powered = 0, gasp = 0, mgmt = 0, sync = 0, temp = 0, uv = 0, port = 0, cut = 0;
    double loss = 0;
};

struct OrigLinkRow // last written link.csv state of one link
{
    bool valid = false;
    char routeUp = 0, hole = 0, wired = 0, routeDown = 0;
    double limAB = 0, limBA = 0;
};

struct OrigCdAcc // one carrier-direction, current 10-s window (received side powered only)
{
    int es = 0, ses = 0, runs = 0, lof = 0, lofFade = 0, dead = 0;
    bool prevEs = false; // carried across windows: an ES run that continues is counted once
    double rslMin = 1e9, mseMax = -1e9;
};

struct OrigLdAcc // one link-direction (ld = link*2 + dir), current 10-s window
{
    int full = 0;
    double capMin = 1e18, airMin = 1e18, demMax = 0;
};

struct OrigCount // element -> seconds in the window, in first-seen order
{
    std::vector<std::pair<int, int>> v;

    void Add(int x)
    {
        for (auto& p : v)
        {
            if (p.first == x)
            {
                ++p.second;
                return;
            }
        }
        v.emplace_back(x, 1);
    }
};

struct OrigFlowAcc // one service flow (site, down/up), current 10-s window
{
    int site = -1;
    bool down = true;
    double intended = 0, delivered = 0;
    int zero = 0;
    bool anyOk = false, anyPowered = false;
    int64_t lastOk = -1;                // epoch end of the last window with a delivered second
    std::string lastPath = "\x01";      // path_lds of the last written row (sentinel: none yet)
    OrigCount path, lossy, drop, hole, full;
};

struct OrigState
{
    std::ofstream fNe, fLk, fCd, fLd, fFlow;
    std::vector<OrigNeRow> ne;
    std::vector<OrigLinkRow> lk;
    std::vector<OrigCdAcc> cd;
    std::vector<OrigLdAcc> ld;
    std::vector<char> ldFull;           // this second
    std::vector<double> ldDem, ldLoad;  // this second
    std::vector<OrigFlowAcc> flow;      // index site*2 + (down ? 0 : 1)
    std::vector<int> nodes, links;      // scratch: one routed path
    // high fidelity only: private routing and fluid flows (HighNet::ApplySecond replaces the
    // fluid step there; the engine's routeChanges / offeredSum / deliveredSum are not touched)
    std::vector<std::vector<int>> parentLink, parentNe;
    std::vector<FlowRec> flows;
    std::vector<double> ldCap;
    // realism v1 (0.3): the private copy's VPN flows over the engine's VPN routes, and the joint
    // core + VPN max-min vector (core first, as in StepTrafficLow)
    std::vector<FlowRec> vflows, all;
};

// [TA] realism v2 track TA (radio structure).  State only; the functions
// (Engine::TaInit, TaStepLinks, TaAtt, TaRcfRaiseS) are in the [TA] block after Engine::StepRF.  Every step is off
// under --legacy=1 and for the ids listed in --realismSkip; each has its own appended random stream.
//  2.1 link-shared slow wander mixed into each direction and carrier (variance share s, total sigma kept)
//  2.7 per-link clear-air slow-wander sigma and tau drawn from wander.sigma_db_per_link / wander.tau_s_per_link
//  2.4 one offset per carrier-direction on the background-fade attenuation only (log depth factor), never on the
//      LOF threshold or on scripted (fault) attenuation
//  6.3 carriers of a multi-carrier link fade partly independently in background (per-carrier log depth factor,
//      drawn once per carrier at the start of each background fade episode of the link, both directions alike);
//      remote comm failure of a background-only no-frame episode of the link needs a missing-frame duration drawn
//      once per episode for both sides (5 s with probability rcf_fast_share, else rcf_slow_s); any scripted overlay
//      on the link or its NEs -> 5 s (the old rule)
//  2.9 a small labelled class of links with persistent (recurring) one-sided degradation, never on a fault target
//      or a chronic link
struct TaState
{
    bool on21 = false, on24 = false, on27 = false, on63 = false, on29 = false, any = false;
    double share21 = 0;                           // 2.1 variance share of the link-shared slow wander
    double sig24 = 0;                             // 2.4 sd of the per carrier-direction log depth factor
    double sig63 = 0;                             // 6.3 sd of the per-carrier log depth factor of a fade episode
    double rcfFast = 1, rcfSlowS = 3600;          // 6.3 background no-frame episodes: share raising after 5 s
    double share29 = 0, minDb29 = 10, maxDb29 = 20, duty29 = 0.12, onMeanS29 = 10800; // 2.9 class
    double phi0 = 0, q0 = 0;                      // population slow-wander AR(1) (unit process)
    std::vector<double> sigL, phiL, qL;           // 2.7 per link: sigma (dB), unit AR(1) phi and innovation
    std::vector<double> wL;                       // 2.1 per link: shared unit AR(1) state
    std::vector<Rng> rngL;                        // 2.1 per link stream
    std::vector<double> u;                        // 2.7 per CD: own unit slow wander (innovations of c.ws)
    std::vector<double> g;                        // 2.4 per CD: static log depth factor
    std::vector<double> v;                        // 6.3 per CD: unit normal of the carrier, this fade episode
    std::vector<Rng> rngC;                        // 6.3 per CD stream (direction 0 of a carrier draws for both)
    std::vector<char> bgPrev;                     // 6.3 per link: background fade active in the previous second
    std::vector<double> os;                       // 2.9 per CD: one-sided extra attenuation this second (dB)
    std::vector<int> rcfNeed;                     // 6.3 per link: missing-frame seconds needed this episode
    std::vector<int64_t> rcfLast;                 // 6.3 per link: last second with no frames at either side
    struct OneSided
    {
        int link = -1, dir = 0;
        double db = 0;
        std::vector<std::pair<int64_t, int64_t>> on; // degradation episodes [t0, t1)
    };
    std::vector<OneSided> one;                    // 2.9 class members
};

// [TF] track TF state (realism v2: 7.4 7.5 9.1 9.2 7.6 6.10).  Functions: the [TF] block after Engine::WriteBin;
struct TfPay
{
    uint64_t tcp = 0, udp = 0; // payload bytes of TCP / UDP packets that left one device this second (high)
};

struct TfState
{
    bool resolved = false;
    bool on74 = false, on75 = false, on91 = false, on92 = false, on76 = false, on610 = false;
    // static min-hop routes at t = 0 (all links up), per core in T.cores order (6.10, 7.6 exclusions, 9.2 RTO)
    std::vector<std::vector<int>> pl, pn;
    std::vector<int> coreIdx; // NE index -> slot in T.cores (-1)
    // 7.4 Ethernet level and idle sites
    double idleShare = 0, idleLo = 0.02, idleHi = 0.3, levelSd = 0, idleTarget = 0.41, baseZero = 0, idleEff = 0;
    int idleSites = 0, cappedSites = 0;
    double capUtil = 0.7, capPeak = 2.0;
    std::vector<char> idle;
    // 7.5 low-fidelity peak/mean by rate (table rows: rate Mbit/s; columns: quantiles)
    std::vector<double> prRate, prQ;
    std::vector<std::vector<double>> prRatio;
    double prRho = 0.9, peakWin = 1;
    // 9.1 byte definition: payload x (payload + headers) / payload, plus TCP ACK bytes per reverse payload
    double l2Bytes = 18, ackEvery = 2, fT = 1, fU = 1, fAck = 0;
    // 9.2 TCP: low response (deficit D per TCP flow), high queue and RTO
    double beta = 0.5, tau = 30, decay = 0, qMs = 20, minRto = 0;
    double lossRef = 0.1; // [INT] 9.2 low: path loss at which the TCP deficit may reach 1 (sqrt(p / lossRef) ceiling)
    int qMin = 8, qMax = 2000, qSet = 0;
    std::vector<double> dC, dV;           // deficit per core / VPN flow (low)
    std::vector<signed char> tcpC, tcpV;  // flow carried over TCP (same hash as HighNet::UseTcp)
    std::vector<double> payT, payU;       // per link-direction payload this second, Mbit/s (TCP, UDP)
    std::vector<TfPay> hiPay[2];          // high: per device [0] at a (dir 0), [1] at b (dir 1)
    // 7.6 artefact classes
    double frozenShare = 0, standShare = 0, standBinShare = 0.94;
    bool artDone = false;
    std::vector<char> exLink;                     // links on a scenario's signature footprint or path
    std::vector<char> frozen;                     // ld -> frozen Ethernet port
    std::vector<std::vector<double>> frozenRow;   // ld -> captured row (empty until its first bin)
    std::vector<int> standFrom, standTo;          // receiving carrier-end (cd index) -> standing bins [from, to)
    int nFrozen = 0, nStanding = 0, nExcluded = 0;
    RadioAcc tmp;
};

class HighNet; // ns-3 packet layer (high fidelity)

class Engine
{
  public:
    Config cfg;
    Calib C;
    Topo T;
    std::vector<Fault> faults;
    std::vector<CD> cd;
    std::vector<LinkSt> ls;
    std::vector<NeSt> ns;
    Overlay ov;
    std::vector<Event> events;
    std::vector<std::tuple<int, int64_t, int64_t>> reach; // ne, from, to (relative s)
    int64_t simS = 0;
    int nBins = 0;
    int lastWritten = -1;
    double mseT0 = 0;
    double lat0 = 0, lon0 = 0, kx = 111.32, ky = 110.57;
    std::vector<double> nx, ny;
    bool routeDirty = true;
    std::vector<std::vector<int>> parentLink; // per core index: parent link of each NE (-1)
    std::vector<std::vector<int>> parentNe;
    std::vector<int> coreSlot;                // NE index -> slot in parentLink
    std::vector<FlowRec> flows;
    std::vector<double> ldCap;
    // P-1 rework: leaf-to-leaf VPN flows
    struct Vpn
    {
        int id = 0, src = -1, dst = -1, hops = 0;
        std::string kind; // leaf | extra
        double share = 0; // share of the source's demand
    };
    std::vector<Vpn> vpns;
    std::vector<int> vpnSrcs;                    // distinct VPN sources (NE index)
    std::vector<int> vpnSlot;                    // NE index -> slot in vpnPLink (-1)
    std::vector<std::vector<int>> vpnPLink, vpnPNe;
    std::vector<FlowRec> vflows;                 // 2 per VPN: [2v] src->dst, [2v+1] dst->src
    std::vector<std::string> vpnLastPath;
    std::ofstream fVpnPath;
    double vpnOffered = 0, vpnDelivered = 0;
    double offeredSum = 0, deliveredSum = 0, demandScale = 1;
    int routeChanges = 0;
    HighNet* high = nullptr;
    std::ofstream fRadio, fEth, fDbgRf, fDbgEth, fDbgNe;
    std::vector<std::string> truthBg;
    struct PendAlarm
    {
        int64_t t;
        int ne;
        int key;
        std::string keyStr;
        int64_t dur;
        bool pairCreated = true; // auto-add config_backup_created 20 s later (fix B8)
        // realism v1 (0.7; defaults = the old behaviour, also for N-6)
        int link = -1;      // radio link end the NE raises it on (-1: site level, every co-located NE)
        int state = -1;     // -1: EVENT when dur <= 0 (old rule); 0 EVENT, 1 CLEARED after dur (0 allowed), 2 OPEN
        bool sched = false; // from scheduled_ops: skipped while the state machine holds the same alarm
    };
    std::vector<PendAlarm> pendAlarms; // scheduled-op / nuisance alarms, emitted when due
    std::vector<PendAlarm> pendLater;  // Phase 1 5.4 / 5.6 follow-ups, inserted after each StepNeAlarms loop
    long netGapEvents = 0;             // Phase 1 7.3

    // Phase 1 7.2: INCOMPLETE_INTEGRITY of one PM row.  A carrier-end (carrier >= 1) or Ethernet link end
    // (carrier 0) is persistent with p = share / 0.97 and then flagged in 97 % of its bins; never otherwise.
    // Hash-based (no stream), identical at both fidelities.
    int Incomplete(int l, int car, int side, int bin) const
    {
        if (C.incompleteShare <= 0)
        {
            return 0;
        }
        const Lk& L = T.lk[l];
        const uint64_t id = static_cast<uint64_t>(T.ne[L.a].id) * 1000003ULL + static_cast<uint64_t>(T.ne[L.b].id);
        auto u = [](uint64_t h) { return static_cast<double>(h >> 11) * (1.0 / 9007199254740992.0); };
        const double pe = std::min(1.0, C.incompleteShare / 0.97);
        if (u(HashSeed(cfg.seed, RK_INCOMPLETE, id, static_cast<uint64_t>(car), static_cast<uint64_t>(side))) >= pe)
        {
            return 0;
        }
        return u(HashSeed(cfg.seed, RK_INCOMPLETE, id, static_cast<uint64_t>(car) * 4ULL + static_cast<uint64_t>(side) + 1000,
                          static_cast<uint64_t>(bin))) < 0.97
                   ? 1
                   : 0;
    }
    long bgDevDropped = 0, bgDevAdded = 0, bgDevSites = 0, schedDev = 0, seqRaised = 0, holdCompRaised = 0;
    void EmitPend(const PendAlarm& p);
    std::vector<int> catalogMissing;
    // realism v1 (0.7b/c)
    std::map<std::string, std::string> catScope; // alarm_catalog.json types.<key>.scope
    bool catScopeLoaded = false;
    std::vector<std::vector<int>> siteRadio;     // NE index -> its radio links (one Insight NE per link end)
    int64_t schedHeld = 0;                       // scheduled raises skipped: the state machine held the alarm
    std::chrono::steady_clock::time_point wall0;
    OrigState orig; // --emitOrigState=1 only
    // realism v1 (0.6): high fidelity, trailing window of per-second throughput per link-direction
    std::vector<double> ethWin;  // [ld * ethWinLen + k] ring buffer (Mbit/s)
    std::vector<int> ethWinPos, ethWinN;
    int ethWinLen = 0;
    // [TF] track TF (7.4 7.5 9.1 9.2 7.6 6.10): state; functions in the [TF] block after WriteBin
    TfState tf;
    void TfResolve();
    void TfDemand();
    bool TfTcp(uint64_t a, uint64_t b) const;
    void TfLowCounters();
    double TfRaw(int l, int d, double old) const;
    void TfArtefacts();
    const RadioAcc& TfRadio(const RadioAcc& R, int l, int k, int side, int bin);
    void TfEthRow(int l, int side, int bin, const EthAcc& E, double& cPk, double& cAvg, double& tPk, double& tAvg,
                  double& uPk, double& uAvg, int& uEx, int& tEx, int& cEx);
    void TfHighQueues(ns3::NetDeviceContainer& d, int l);
    void TfHighDevice(ns3::Ptr<ns3::PointToPointNetDevice> dev, int s, int l);
    void TfHighTcp(double rs, uint32_t pkt);
    void TfHighCollect(double rs);
    std::string TfManifest() const;

    int CdIndex(int l, int k, int d) const
    {
        return T.lk[l].cdBase + k * 2 + d;
    }

    int64_t Epoch(int64_t t) const
    {
        return cfg.startEpoch + t;
    }

    // ------------------------------------------------------------------ events
    int Raise(int ne, int link, int car, int key, int64_t t, bool instant = false)
    {
        Event e;
        e.ne = ne;
        e.link = link;
        e.car = car;
        e.key = key;
        e.raised = t;
        e.instant = instant;
        events.push_back(e);
        return static_cast<int>(events.size()) - 1;
    }

    void Clear(int ev, int64_t t)
    {
        if (ev >= 0 && events[ev].cleared < 0)
        {
            events[ev].cleared = t;
        }
    }

    // generic debounced alarm: raise after `ra` consecutive true seconds, clear after `ca` false seconds
    void Fsm(AlarmFsm& f, bool cond, int ra, int ca, int ne, int link, int car, int key, int64_t t)
    {
        FsmH(f, cond, cond, ra, ca, ne, link, car, key, t);
    }

    // with hysteresis: `cond` raises, `stay` (a weaker condition) keeps the alarm up
    void FsmH(AlarmFsm& f, bool cond, bool stay, int ra, int ca, int ne, int link, int car, int key, int64_t t)
    {
        if (!f.on)
        {
            f.run = cond ? f.run + 1 : 0;
            if (f.run >= ra)
            {
                f.on = true;
                f.run = 0;
                f.ev = Raise(ne, link, car, key, t);
                if (key == AK_RADIO_LOF)
                {
                    Raise(ne, link, car, AK_IF_DOWN, t, true);
                }
                else if (key == AK_ETH_LOC)
                {
                    TeEthIf(f.ev, t, true); // [TE] 6.7
                }
            }
        }
        else
        {
            f.run = stay ? 0 : f.run + 1;
            if (f.run >= ca)
            {
                f.on = false;
                f.run = 0;
                Clear(f.ev, t);
                if (key == AK_ETH_LOC)
                {
                    TeEthIf(f.ev, t, false); // [TE] 6.7
                }
                f.ev = -1;
                if (key == AK_RADIO_LOF)
                {
                    Raise(ne, link, car, AK_IF_UP, t, true);
                }
            }
        }
    }

    void FsmReset(AlarmFsm& f, int64_t t)
    {
        if (f.on)
        {
            Clear(f.ev, t);
        }
        f = AlarmFsm();
    }

    // ------------------------------------------------------------------ geometry
    void Geo()
    {
        int n = 0;
        for (auto& e : T.ne)
        {
            if (e.hasLatLon)
            {
                lat0 += e.lat;
                lon0 += e.lon;
                ++n;
            }
        }
        if (n)
        {
            lat0 /= n;
            lon0 /= n;
        }
        kx = 111.32 * std::cos(lat0 * kPi / 180);
        nx.resize(T.ne.size());
        ny.resize(T.ne.size());
        for (size_t i = 0; i < T.ne.size(); ++i)
        {
            nx[i] = T.ne[i].hasLatLon ? (T.ne[i].lon - lon0) * kx : 0;
            ny[i] = T.ne[i].hasLatLon ? (T.ne[i].lat - lat0) * ky : 0;
        }
    }

    double DistToLink(double x, double y, int l) const
    {
        double ax = nx[T.lk[l].a], ay = ny[T.lk[l].a], bx = nx[T.lk[l].b], by = ny[T.lk[l].b];
        double dx = bx - ax, dy = by - ay, L2 = dx * dx + dy * dy;
        double u = L2 > 0 ? std::max(0.0, std::min(1.0, ((x - ax) * dx + (y - ay) * dy) / L2)) : 0;
        double px = ax + u * dx - x, py = ay + u * dy - y;
        return std::sqrt(px * px + py * py);
    }

    // ------------------------------------------------------------------ init
    void Init()
    {
        simS = static_cast<int64_t>(std::llround(cfg.simHours * 3600.0));
        if (simS < 900)
        {
            Die("--simHours must cover at least one 15-min bin");
        }
        nBins = static_cast<int>(simS / 900);
        C.Load(cfg.calib);
        C.legacy = cfg.legacy != 0;
        C.Resolve();
        LoadTopology(T, cfg.topo, C, cfg.seed);
        Geo();
        mseT0 = C.mseVsDepth.At(0);
        // carrier-directions
        int ncd = 0;
        for (auto& L : T.lk)
        {
            L.cdBase = ncd;
            ncd += 2 * L.nCar;
        }
        cd.resize(ncd);
        ns.resize(T.ne.size());
        ls.resize(T.lk.size());
        for (size_t i = 0; i < T.ne.size(); ++i)
        {
            uint64_t id = static_cast<uint64_t>(T.ne[i].id);
            ns[i].rngGap = Rng(HashSeed(cfg.seed, RK_NE_GAP, id));
            ns[i].rngPoll = Rng(HashSeed(cfg.seed, RK_NE_POLL, id));
            ns[i].rngDemand = Rng(HashSeed(cfg.seed, RK_SITE_DEMAND, id));
            ns[i].pollPhase = static_cast<int>(ns[i].rngPoll.U() * std::max(1.0, C.pollPeriod));
        }
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            const Lk& L = T.lk[l];
            uint64_t ia = static_cast<uint64_t>(T.ne[L.a].id), ib = static_cast<uint64_t>(T.ne[L.b].id);
            ls[l].rngFade = Rng(HashSeed(cfg.seed, RK_LINK_FADE, ia, ib));
            Rng rattr(HashSeed(cfg.seed, RK_LINKATTR, ia, ib, 99));
            for (int k = 0; k < L.nCar; ++k)
            {
                for (int d = 0; d < 2; ++d)
                {
                    CD& c = cd[CdIndex(static_cast<int>(l), k, d)];
                    c.link = static_cast<int>(l);
                    c.car = k;
                    c.dir = d;
                    c.rxNe = d == 0 ? L.b : L.a;
                    c.txNe = d == 0 ? L.a : L.b;
                    c.rng = Rng(HashSeed(cfg.seed, RK_CD_WANDER, ia * 1000003ULL + ib, static_cast<uint64_t>(k), static_cast<uint64_t>(d)));
                    c.rngBurst = Rng(HashSeed(cfg.seed, RK_CD_BURST, ia * 1000003ULL + ib, static_cast<uint64_t>(k), static_cast<uint64_t>(d)));
                    c.nominal = L.designedRsl + C.carrierOffsetSigma * rattr.Normal();
                    c.txNom = L.txPower;
                    c.pathLoss = c.txNom - c.nominal;
                    c.thr = L.rxThr;
                    c.t1 = L.designedRsl - C.rslT1BelowDb;
                    c.t1pm = C.legacy ? c.t1 : C.rslT1AbsDbm;
                    c.tOor = C.legacy ? c.t1 : C.rslOorAbsDbm;
                    c.t2 = L.designedRsl - C.rslT2BelowDb;
                    c.mseThr = L.mseReq[L.maxProfile];
                    if (!C.legacy && L.mseNom < C.mseDegradeDb - 2.0)
                    {
                        c.mseThr = C.mseDegradeDb; // P-1 rework: measured degrade threshold
                    }
                    c.prof = L.maxProfile;
                    if (L.xpic)
                    {
                        int pk = k ^ 1;
                        if (pk < L.nCar)
                        {
                            c.partner = CdIndex(static_cast<int>(l), pk, d);
                        }
                    }
                    ns[c.rxNe].rxCds.push_back(CdIndex(static_cast<int>(l), k, d));
                    // stationary start of the wander processes
                    c.ws = C.wanderSigma * c.rng.Normal();
                    c.wf = C.fastSigma * c.rng.Normal();
                }
            }
        }
        ov.Size(cd.size(), T.ne.size(), T.lk.size());
        InitDemand();
        if (!cfg.legacy)
        {
            SelectVpns();
            PrepRealism();
            TbInit(); // [TB]
        }
        if (cfg.background)
        {
            InitBackground();
        }
        if (!cfg.legacy)
        {
            DrawOorThresholds(); // step 0.1: after the chronic draw, before any fault is parsed
            TdInit(); // [TD] 1.1 / 5.1 / 5.2 / 5.5 / 5.7
            // [TC] 3.2 ATPC set-point above the RX thresholds.  [fix] after TdInit: TD 5.2 re-draws a tight 1727
            // threshold for its chronic RX-level emitters, and a set-point sized before that sat at or below the 1727
            // clear level, so the first chronic dip latched a 1727 alarm that never cleared.  TdInit reads no ATPC state
            // and draws no stream that TcInitAtpc uses, so only the ATPC range of those ends changes.
            TcInitAtpc();
        }
        TeInit(); // [TE] switches and calibration of 6.4-6.9 (before Footprint: 6.6 mode=mix)
        faults = ParseFaults(cfg.faults, T, simS, cfg.seed);
        for (auto& f : faults)
        {
            Footprint(f);
        }
        D5Build(); // [fix] D5 exclusion sets (target + signature path), after the footprints
        TaInit(); // [TA] 2.1/2.4/2.7/2.9/6.3 (after the faults: 2.9 avoids fault-touched links)
        TgInit(); // [TG] 6.1 / 2.3 / C1 / C2 (no-op under --legacy=1)
        coreSlot.assign(T.ne.size(), -1);
        for (size_t c = 0; c < T.cores.size(); ++c)
        {
            coreSlot[T.cores[c]] = static_cast<int>(c);
        }
        parentLink.assign(T.cores.size(), std::vector<int>(T.ne.size(), -1));
        parentNe.assign(T.cores.size(), std::vector<int>(T.ne.size(), -1));
        ldCap.assign(T.lk.size() * 2, 0);
        if (!cfg.alarmCatalog.empty())
        {
            CheckCatalog();
        }
    }

    // realism v1 step 0.1 (the pop-up stays only on the rare links where real data allows it; elsewhere
    // the fault shows in the PM only): one RX-level (1727) threshold per radio carrier-direction, drawn once from
    // model.rsl_oor_threshold on its own appended stream (RK_RSL_OOR).  Never depends on the faults, so a fault
    // target cannot be recognised from its threshold.  clear air = carrier nominal - chronic attenuation.
    int oorTight = 0, oorAbs = 0;
    void DrawOorThresholds()
    {
        for (size_t i = 0; i < cd.size(); ++i)
        {
            CD& c = cd[i];
            const Lk& L = T.lk[c.link];
            if (!L.isRadio)
            {
                continue;
            }
            uint64_t ia = static_cast<uint64_t>(T.ne[L.a].id), ib = static_cast<uint64_t>(T.ne[L.b].id);
            Rng r(HashSeed(cfg.seed, RK_RSL_OOR, ia * 1000003ULL + ib, static_cast<uint64_t>(c.car), static_cast<uint64_t>(c.dir)));
            double u = r.U(), u2 = r.U();
            double clearAir = c.nominal - ls[c.link].chronic;
            if (u < C.oorShareTight)
            {
                c.tOor = clearAir - C.oorTightOffsetQ.At(u2);
                ++oorTight;
            }
            else
            {
                c.tOor = std::min(C.oorAbsQ.At(u2), clearAir - C.oorMinHeadroomDb);
                ++oorAbs;
            }
        }
    }

    // highest 1727 threshold over the carriers received at one end of link l (side 0 = A, 1 = Z); NAN if none
    double OorEnd(int l, int side) const
    {
        const Lk& L = T.lk[l];
        double m = NAN;
        for (int k = 0; L.isRadio && k < L.nCar; ++k)
        {
            const CD& c = cd[CdIndex(l, k, side == 0 ? 1 : 0)];
            m = std::isnan(m) ? c.tOor : std::max(m, c.tOor);
        }
        return m;
    }

    // [TC] realism v2 track TC: 3.2 ATPC set-point, 2.5 / 2.10 background fades ---------------------------------
    int tcAtpcLinks = 0, tcFixedLinks = 0, tcAtpcCds = 0, tcFadesOwn = 0, tcFadesCell = 0, tcCells = 0;
    double tcAtpcRangeSum = 0, tcRho = 0, tcRateSlope = 0;
    struct TcSeg
    {
        int64_t t0, t1;
        double w, cum;
    };
    std::vector<TcSeg> tcSeg; // run split at hour boundaries, cumulative start weight (2.10)

    // 3.2: usable ATPC range per carrier-direction.  The set-point (clear-air nominal - range) stays above the drawn
    // RX-level (1727) threshold + hysteresis and above the LOF threshold + near-threshold band by the dead band plus a
    // guard, so back-off never raises RFU RX level out of range.  After DrawOorThresholds.
    void TcInitAtpc()
    {
        for (const auto& L : T.lk)
        {
            tcFixedLinks += L.isRadio && L.acmFixed ? 1 : 0;
            tcAtpcLinks += L.isRadio && L.atpc ? 1 : 0;
        }
        if (!RealismOn("3.2"))
        {
            return;
        }
        for (auto& c : cd)
        {
            const Lk& L = T.lk[c.link];
            if (!L.isRadio || !L.atpc)
            {
                continue;
            }
            const double clear = c.nominal - ls[c.link].chronic;
            const double floor = std::max(c.tOor + C.alarmHystDb, c.thr + C.nearThrBandDb);
            c.atpcR = std::max(0.0, std::min(C.tcAtpcRangeDb, clear - floor - C.tcAtpcDeadbandDb - C.tcAtpcGuardDb));
            c.atpcBo = c.atpcR;
            tcAtpcRangeSum += c.atpcR;
            ++tcAtpcCds;
        }
    }

    static double TcPhi(double x)
    {
        return 0.5 * std::erfc(-x / std::sqrt(2.0));
    }

    // 2.10: start weights per hour (fades.start_hour_profile); flat when the step is off
    void TcBuildHour(bool on210)
    {
        tcSeg.clear();
        double acc = 0;
        for (int64_t t = 0; t < simS;)
        {
            const int64_t e = Epoch(t);
            const int h = static_cast<int>((((e % 86400) + 86400) % 86400) / 3600);
            const int64_t nx1 = std::min<int64_t>(simS, t + (3600 - (((e % 3600) + 3600) % 3600)));
            const double w = on210 && C.tcFadeHour.size() == 24 ? std::max(0.0, C.tcFadeHour[h]) : 1.0;
            acc += w * static_cast<double>(nx1 - t);
            tcSeg.push_back({t, nx1, w, acc});
            t = nx1;
        }
    }

    int64_t TcStart(double u) const
    {
        if (tcSeg.empty() || tcSeg.back().cum <= 0)
        {
            return static_cast<int64_t>(u * simS);
        }
        const double x = u * tcSeg.back().cum;
        auto it = std::lower_bound(tcSeg.begin(), tcSeg.end(), x, [](const TcSeg& g, double v) { return g.cum < v; });
        if (it == tcSeg.end())
        {
            --it;
        }
        const double prev = it == tcSeg.begin() ? 0.0 : (it - 1)->cum;
        const double dt = it->w > 0 ? (x - prev) / it->w : 0.0;
        return std::max(it->t0, std::min(it->t1 - 1, it->t0 + static_cast<int64_t>(dt)));
    }

    // one fade: 2.5 draws the de-quantised true duration (no 60-s floor); else the first-model duration with its floor
    FadeEvt TcFade(Rng& r, bool on25, int64_t start) const
    {
        FadeEvt e;
        e.start = start;
        const double dmin = on25 ? C.tcFadeTrueDurMin.At(r.U()) : C.fadeDurMin.At(r.U());
        e.dur = on25 ? std::max<int64_t>(1, std::llround(dmin * 60.0))
                     : std::max<int64_t>(60, static_cast<int64_t>(dmin * 60.0));
        e.depth = C.fadeDepth.At(r.U());
        return e;
    }

    void TcAddFade(int l, const FadeEvt& e, int cell)
    {
        const Lk& L = T.lk[l];
        ls[l].fades.push_back(e);
        std::ostringstream os;
        os << "{\"id\":\"BG\",\"kind\":\"fade\",\"target\":\"" << L.id << "\",\"t0\":" << e.start
           << ",\"t1\":" << std::min(simS, e.start + e.dur) << ",\"params\":{\"depth_db\":" << Fmt(e.depth, 1);
        if (cell >= 0)
        {
            os << ",\"cell\":" << cell;
        }
        os << "},\"affected_ne_ids\":[" << T.ne[L.a].id << "," << T.ne[L.b].id << "],\"affected_link_ids\":[\"" << L.id
           << "\"],\"root_ne_ids\":[],\"root_link_ids\":[\"" << L.id << "\"]}";
        truthBg.push_back(os.str());
    }

    // 2.5 / 2.10 background fades (replaces the per-link Poisson loop of InitBackground while either step is on).
    // Rate: the calibrated per-link rate quantile, its rank coupled (Gaussian copula) to the hop's susceptibility
    // len^a * f^b (ITU-R P.530 ordering, exponents fitted on Network A); the copula keeps the marginal
    // per-link rate distribution and gives E[ln rate | hop] about the fitted elasticities.  A share
    // fades.cluster.share of the fades starts in fade cells (rain cells / fronts): a centre link picked by rate, a
    // radius (km between link midpoints; hops where coordinates are missing), members join with a probability and a
    // start lag.  Own streams: RK_TC_FADE per link, RK_TC_CELL for the cells.
    void TcInitFades(bool on25, bool on210)
    {
        TcBuildHour(on210);
        std::vector<int> rl;
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            if (T.lk[l].isRadio)
            {
                rl.push_back(static_cast<int>(l));
            }
        }
        if (rl.empty())
        {
            return;
        }
        const double days = static_cast<double>(simS) / 86400.0;
        const double cs = on25 && rl.size() >= 2 ? std::max(0.0, std::min(0.95, C.tcClusterShare)) : 0.0;
        std::vector<double> sus(T.lk.size(), 0.0), rate(T.lk.size(), 0.0);
        double m = 0, m2 = 0;
        for (int l : rl)
        {
            const Lk& L = T.lk[l];
            sus[l] = C.tcRateLenExp * std::log(std::max(0.05, L.distKm)) +
                     C.tcRateFreqExp * std::log(std::max(0.5, L.freqMhz / 1000.0));
            m += sus[l];
            m2 += sus[l] * sus[l];
        }
        m /= static_cast<double>(rl.size());
        const double sd = std::sqrt(std::max(0.0, m2 / static_cast<double>(rl.size()) - m * m));
        const double q25 = C.fadeRate.At(0.25), q75 = C.fadeRate.At(0.75);
        const double sdLog = (q25 > 0 && q75 > q25) ? std::log(q75 / q25) / 1.349 : 1.0;
        tcRho = !on25 || sd < 1e-9 ? 0.0 : C.tcRateRho >= 0 ? std::min(0.95, C.tcRateRho) : std::min(0.95, sd / sdLog);
        double sxy = 0; // manifest check: OLS slope of ln(per-link rate) on the susceptibility (fitted elasticity ~1)
        for (int l : rl)
        {
            const Lk& L = T.lk[l];
            Rng r(HashSeed(cfg.seed, RK_TC_FADE, static_cast<uint64_t>(T.ne[L.a].id), static_cast<uint64_t>(T.ne[L.b].id)));
            const double z = sd > 1e-9 ? (sus[l] - m) / sd : 0.0;
            const double u = TcPhi(tcRho * z + std::sqrt(1.0 - tcRho * tcRho) * r.Normal());
            rate[l] = std::max(0.0, C.fadeRate.At(u));
            const int n = r.Poisson((1.0 - cs) * rate[l] * days);
            sxy += (sus[l] - m) * std::log(rate[l] + 1e-3);
            for (int i = 0; i < n; ++i)
            {
                const int64_t st = TcStart(r.U());
                TcAddFade(l, TcFade(r, on25, st), -1);
                ++tcFadesOwn;
            }
        }
        tcRateSlope = sd > 1e-9 ? sxy / (sd * sd * static_cast<double>(rl.size())) : 0.0;
        if (cs > 0)
        {
            Rng rc(HashSeed(cfg.seed, RK_TC_CELL, 1));
            std::vector<double> cum;
            double tot = 0;
            for (int l : rl)
            {
                tot += rate[l];
                cum.push_back(tot);
            }
            const int K = tot > 0 ? rc.Poisson(cs * tot * days) : 0;
            auto geoOk = [&](int l) { return T.ne[T.lk[l].a].hasLatLon && T.ne[T.lk[l].b].hasLatLon; };
            int placed = 0;
            for (int guard = 0; placed < K && guard < 200000; ++guard)
            {
                const double uc = rc.U() * tot, ur = rc.U(), ut = rc.U();
                const size_t ci = static_cast<size_t>(std::upper_bound(cum.begin(), cum.end(), uc) - cum.begin());
                const int c = rl[std::min(ci, rl.size() - 1)];
                const double R = std::max(0.0, C.tcCellRadiusKm.At(ur));
                const int64_t t0 = TcStart(ut);
                std::vector<int> mem;
                std::vector<std::pair<double, int>> near;
                const int size = std::max(1, static_cast<int>(std::lround(C.tcCellSize.At(rc.U()))));
                if (geoOk(c))
                {
                    const double cx = 0.5 * (nx[T.lk[c].a] + nx[T.lk[c].b]), cy = 0.5 * (ny[T.lk[c].a] + ny[T.lk[c].b]);
                    for (int l : rl)
                    {
                        if (l == c || !geoOk(l))
                        {
                            continue;
                        }
                        const double dx = 0.5 * (nx[T.lk[l].a] + nx[T.lk[l].b]) - cx;
                        const double dy = 0.5 * (ny[T.lk[l].a] + ny[T.lk[l].b]) - cy;
                        if (dx * dx + dy * dy <= R * R)
                        {
                            near.emplace_back(dx * dx + dy * dy, l);
                        }
                    }
                    std::sort(near.begin(), near.end()); // nearest members first (cell size cap)
                    for (const auto& pr : near)
                    {
                        mem.push_back(pr.second);
                    }
                }
                else
                {
                    // hop neighbourhood: radio links touching an NE within (hops - 1) of the centre link's ends
                    std::vector<int> dist(T.ne.size(), -1), q{T.lk[c].a, T.lk[c].b};
                    dist[T.lk[c].a] = 0;
                    dist[T.lk[c].b] = 0;
                    const int H = std::max(1, static_cast<int>(std::lround(C.tcCellHops)));
                    for (size_t qi = 0; qi < q.size(); ++qi)
                    {
                        const int x = q[qi];
                        if (dist[x] >= H - 1)
                        {
                            continue;
                        }
                        for (int l : T.ne[x].links)
                        {
                            const int y = T.lk[l].a == x ? T.lk[l].b : T.lk[l].a;
                            if (dist[y] < 0)
                            {
                                dist[y] = dist[x] + 1;
                                q.push_back(y);
                            }
                        }
                    }
                    std::set<int> ms;
                    for (int x : q) // BFS order: nearest members first
                    {
                        for (int l : T.ne[x].links)
                        {
                            if (l != c && T.lk[l].isRadio && ms.insert(l).second)
                            {
                                mem.push_back(l);
                            }
                        }
                    }
                }
                const int cellId = tcCells++;
                TcAddFade(c, TcFade(rc, true, t0), cellId);
                ++placed;
                ++tcFadesCell;
                int joined = 1;
                for (int l : mem)
                {
                    if (joined >= size)
                    {
                        break;
                    }
                    const double uj = rc.U(), ul = rc.U();
                    if (uj >= C.tcCellJoin)
                    {
                        continue;
                    }
                    ++joined;
                    const int64_t st = t0 + static_cast<int64_t>(-std::log(std::max(1e-12, 1.0 - ul)) * C.tcCellLagMeanS);
                    if (st >= simS)
                    {
                        continue;
                    }
                    TcAddFade(l, TcFade(rc, true, st), cellId);
                    ++placed;
                    ++tcFadesCell;
                }
            }
        }
        for (int l : rl)
        {
            std::sort(ls[l].fades.begin(), ls[l].fades.end(), [](const FadeEvt& x, const FadeEvt& y) { return x.start < y.start; });
        }
    }

    // realism v1 (0.7b/c): radio link ends per site and the catalog scope of every alarm key
    void PrepRealism()
    {
        siteRadio.assign(T.ne.size(), {});
        for (size_t i = 0; i < T.ne.size(); ++i)
        {
            for (int l : T.ne[i].links)
            {
                if (T.lk[l].isRadio)
                {
                    siteRadio[i].push_back(l);
                }
            }
        }
        if (cfg.alarmCatalog.empty())
        {
            if (cfg.background)
            {
                Warn("realism v1: no --alarmCatalog, so the alarm scopes are unknown: NE-scope background events stay "
                     "site-level (manifest realism.ne_events_by_link = false)");
            }
            return;
        }
        std::ifstream t(cfg.alarmCatalog);
        if (!t)
        {
            return;
        }
        JVal cat = LoadJsonFile(cfg.alarmCatalog);
        const JVal* keys = cat.Get("types") ? cat.Get("types") : (cat.Get("keys") ? cat.Get("keys") : &cat);
        if (keys && keys->t == JVal::OBJ)
        {
            for (const auto& kv : keys->o)
            {
                const JVal* s = kv.second.Get("scope");
                if (s && s->t == JVal::STR)
                {
                    catScope[kv.first] = s->s;
                }
            }
        }
        catScopeLoaded = !catScope.empty();
    }

    // NE-scope key: the writer raises a site-level event on every co-located NE (scope ne, other, slot,
    // unit); radio / radio_group keys already go to one link end (writer fix B14), eth to the first NE
    bool IsNeScope(const std::string& key) const
    {
        auto it = catScope.find(key);
        if (it == catScope.end())
        {
            return false;
        }
        const std::string& s = it->second;
        return s == "ne" || s == "other" || s == "slot" || s == "unit";
    }

    // [TM] 10.10: a background key of catalog scope radio / radio_group has no NE to go
    // to on a site without a radio link end (a leased-line-only site).  Such an event is
    // dropped after all of its draws (no random stream moves).  Before, it was written on the site's NE, which
    // cm_link does not list: validator join FAIL on cases with the Network E calibration (its
    // rsl_below_threshold background rate).  False under --legacy=1 and with --realismSkip=10.10.
    bool RadioScopeNoEnd(const std::string& key, int k) const
    {
        if (cfg.legacy || !RealismOn("10.10") || siteRadio.empty() || k > 0)
        {
            return false;
        }
        auto it = catScope.find(key);
        return it != catScope.end() && (it->second == "radio" || it->second == "radio_group");
    }

    // realism v1 (0.7a): STATE and duration of one background / scheduled raise from the calibrated shares
    // and `cleared` quantiles, on its own stream h (no existing draw moves).  CLEARED may last 0 s
    // (real Network A / Network B: NE clear time = raise time).  Keys without the nested schema keep the old rule.
    // Phase 1 5.3: device of the radio link end of site `ne` on link l (node type for l < 0)
    std::string EndDev(int ne, int l) const
    {
        if (l < 0)
        {
            return T.ne[ne].deviceType;
        }
        const Lk& L = T.lk[l];
        const std::string& d = L.a == ne ? L.dtA : L.dtB;
        return d.empty() ? T.ne[ne].deviceType : d;
    }

    // Phase 1 5.3: per-device rate factor of a background key (row share on the device / NE share of it in the
    // operator's mix); -1 when the key has no device split (old behaviour)
    double DevW(const std::string& key, const std::string& dev) const
    {
        if (cfg.legacy || !C.devProfOk)
        {
            return -1;
        }
        auto it = C.keyDevShare.find(key);
        if (it == C.keyDevShare.end())
        {
            return -1;
        }
        auto r = it->second.find(dev);
        if (r == it->second.end())
        {
            return 0;
        }
        double tot = 0, n = 0;
        for (const auto& s : C.devShare)
        {
            tot += s.second;
            n += s.first == dev ? s.second : 0;
        }
        return n > 0 ? r->second / (n / std::max(1e-12, tot)) : 0;
    }

    bool SeqOn() const
    {
        return !cfg.legacy && C.seqSteps.size() >= 2;
    }

    bool SeqFollower(const std::string& key) const // 5.4: a non-first step comes only from the sequence
    {
        if (!SeqOn())
        {
            return false;
        }
        for (size_t i = 1; i < C.seqSteps.size(); ++i)
        {
            if (C.seqSteps[i] == key)
            {
                return true;
            }
        }
        return false;
    }

    void DrawAlarmState(PendAlarm& p, uint64_t h) const
    {
        auto it = C.alarmState.find(p.keyStr);
        if (it == C.alarmState.end())
        {
            return;
        }
        const Calib::AlarmStateModel& m = it->second;
        Rng r(h);
        const double u = r.U() * (m.pEvent + m.pCleared + m.pOpen), v = r.U();
        if (u < m.pEvent)
        {
            p.state = 0;
            p.dur = 0;
        }
        else if (u < m.pEvent + m.pCleared)
        {
            p.state = 1;
            p.dur = m.cleared.Ok() ? std::max<int64_t>(0, static_cast<int64_t>(std::llround(m.cleared.At(v)))) : 0;
        }
        else
        {
            p.state = 2;
            p.dur = 0;
        }
    }

    // realism v1 (0.7b): does the state machine hold alarm `key` on NE ne (on link end `link`, any if -1)
    bool FsmHolds(int key, int ne, int link) const
    {
        auto side = [&](int l) { return T.lk[l].a == ne ? 0 : 1; }; // LinkSt fRem / fMc / fPort index
        auto any = [&](const std::function<bool(int)>& pred) {
            if (link >= 0)
            {
                return pred(link);
            }
            for (int l : T.ne[ne].links)
            {
                if (pred(l))
                {
                    return true;
                }
            }
            return false;
        };
        switch (key)
        {
        case AK_REMOTE_COMM:
            return any([&](int l) { return T.lk[l].isRadio && ls[l].fRem[side(l)].on; });
        case AK_MC_ABC_LOF:
            return any([&](int l) { return T.lk[l].isRadio && ls[l].fMc[side(l)].on; });
        case AK_ETH_LOC:
            return ns[ne].fNe[NA_PORT].on || any([&](int l) { return ls[l].fPort[side(l)].on; });
        case AK_TEMP:
            return ns[ne].fNe[NA_TEMP].on;
        case AK_UNDER_V:
            return ns[ne].fNe[NA_UV].on;
        case AK_SYNC_HOLD:
            return ns[ne].fNe[NA_SYNC].on;
        case AK_LOST_CONTACT:
            return ns[ne].lcOpen;
        case AK_RADIO_LOF:
        case AK_RSL_OOR:
        case AK_MSE_EXC:
        case AK_UNIT_COMM:
            return any([&](int l) {
                if (!T.lk[l].isRadio)
                {
                    return false;
                }
                const int d = T.lk[l].b == ne ? 0 : 1; // direction received at ne
                for (int k = 0; k < T.lk[l].nCar; ++k)
                {
                    const CD& c = cd[CdIndex(l, k, d)];
                    const AlarmFsm& f = key == AK_RADIO_LOF ? c.fLof
                                        : key == AK_RSL_OOR ? c.fRsl
                                        : key == AK_MSE_EXC ? c.fMse
                                                            : c.fUnit;
                    if (f.on)
                    {
                        return true;
                    }
                }
                return false;
            });
        default:
            return false;
        }
    }

    void CheckCatalog()
    {
        std::ifstream t(cfg.alarmCatalog);
        if (!t)
        {
            Warn("alarm catalog " + cfg.alarmCatalog + " not found; provisional keys used unchecked");
            return;
        }
        JVal cat = LoadJsonFile(cfg.alarmCatalog);
        const JVal* keys = cat.Get("types") ? cat.Get("types") : (cat.Get("keys") ? cat.Get("keys") : &cat);
        for (int k = 0; k < AK_COUNT; ++k)
        {
            if (kAlarmKeys[k][0] && !keys->Get(kAlarmKeys[k]))
            {
                catalogMissing.push_back(k);
            }
        }
    }

    void InitDemand()
    {
        // base demand per site: utilisation of its access (tree) link sampled from eth.util_avg_pct,
        // divided over the sites carried by that link (subtree), down/up split by eth.up_down_ratio
        for (size_t i = 0; i < T.ne.size(); ++i)
        {
            const Ne& n = T.ne[i];
            if (n.isCore)
            {
                continue;
            }
            double capAcc = n.treeLink >= 0 ? T.lk[n.treeLink].capMbps : 0;
            if (capAcc <= 0)
            {
                for (int l : n.links)
                {
                    capAcc = std::max(capAcc, T.lk[l].capMbps);
                }
            }
            // fix B12: Insight AU is an integer percent, so eth.util_avg_pct has
            // p10..p50 = 0 for Network A and half of the sites got zero demand (traffic-only faults
            // invisible there).  A reading of 0 means < 0.5 %: floor at half the rounding step;
            // the network-wide rescale below keeps the calibrated mean.
            double util = std::max(0.25, C.utilAvgPct.At(ns[i].rngDemand.U())) / 100.0;
            double tot = util * capAcc / std::max(1, n.subtreeSize);
            ns[i].baseDown = tot / (1.0 + C.upDownRatio);
            ns[i].baseUp = tot - ns[i].baseDown;
            ns[i].demZ = ns[i].rngDemand.Normal();
        }
        // [ASM] calibrate the network-wide level: scale all site demands so that the mean utilisation
        // over radio link-directions (static tree routing, envelope 1) equals the mean of eth.util_avg_pct
        std::vector<double> load(T.lk.size() * 2, 0.0);
        for (size_t i = 0; i < T.ne.size(); ++i)
        {
            for (int x = static_cast<int>(i); x >= 0 && T.ne[x].father >= 0; x = T.ne[x].father)
            {
                int l = T.ne[x].treeLink;
                if (l < 0)
                {
                    continue;
                }
                int dDown = T.lk[l].a == T.ne[x].father ? 0 : 1; // direction father -> x
                load[l * 2 + dDown] += ns[i].baseDown;
                load[l * 2 + (1 - dDown)] += ns[i].baseUp;
            }
        }
        double su = 0;
        int nu = 0;
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            if (T.lk[l].capMbps <= 0)
            {
                continue;
            }
            for (int d = 0; d < 2; ++d)
            {
                su += 100.0 * load[l * 2 + d] / T.lk[l].capMbps;
                ++nu;
            }
        }
        double target = C.utilAvgPct.Mean();
        demandScale = (su > 0 && nu > 0) ? target / (su / nu) : 1.0;
        for (auto& s : ns)
        {
            s.baseDown *= demandScale;
            s.baseUp *= demandScale;
        }
        TfDemand(); // [TF] 7.4 idle sites and level spread / 6.10 sized on the routed paths
        if (!cfg.legacy)
        {
            // P-1 rework: each site follows the network daily shape raised to its own exponent k
            // (k = exp(sd*z)), renormalised to a daily mean of 1, plus a slow drift.  Own streams.
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                NeSt& s = ns[i];
                s.rngShape = Rng(HashSeed(cfg.seed, RK_SITE_SHAPE, static_cast<uint64_t>(T.ne[i].id)));
                s.shapeK = std::exp(C.siteShapeSd * s.rngShape.Normal());
                double m = 0;
                for (int h = 0; h < 24; ++h)
                {
                    m += std::pow(std::max(1e-6, C.diurnalEth[h]), s.shapeK);
                }
                s.shapeNorm = m / 24.0;
                s.demS = s.rngShape.Normal();
                // exceptions: a share of sites runs its daily curve shifted in time
                if (s.rngShape.U() < C.siteShiftShare)
                {
                    s.shapeShiftH = C.siteShiftSdH * s.rngShape.Normal();
                }
            }
        }
    }

    void InitBackground()
    {
        // per-link Poisson fade events and chronic extra attenuation
        const bool tcFades = !cfg.legacy && (RealismOn("2.5") || RealismOn("2.10")); // [TC]
        if (tcFades)
        {
            TcInitFades(RealismOn("2.5"), RealismOn("2.10"));
        }
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            const Lk& L = T.lk[l];
            if (!L.isRadio)
            {
                continue;
            }
            LinkSt& s = ls[l];
            Rng& r = s.rngFade;
            double rate = std::max(0.0, C.fadeRate.At(r.U()));
            int n = tcFades ? 0 : r.Poisson(rate * simS / 86400.0); // [TC] 2.5/2.10: fades drawn in TcInitFades
            for (int i = 0; i < n; ++i)
            {
                FadeEvt e;
                e.start = static_cast<int64_t>(r.U() * simS);
                e.dur = std::max<int64_t>(60, static_cast<int64_t>(C.fadeDurMin.At(r.U()) * 60.0));
                e.depth = C.fadeDepth.At(r.U());
                s.fades.push_back(e);
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"fade\",\"target\":\"" << L.id << "\",\"t0\":" << e.start
                   << ",\"t1\":" << std::min(simS, e.start + e.dur) << ",\"params\":{\"depth_db\":" << Fmt(e.depth, 1)
                   << "},\"affected_ne_ids\":[" << T.ne[L.a].id << "," << T.ne[L.b].id << "],\"affected_link_ids\":[\""
                   << L.id << "\"],\"root_ne_ids\":[],\"root_link_ids\":[\"" << L.id << "\"]}";
                truthBg.push_back(os.str());
            }
            std::sort(s.fades.begin(), s.fades.end(), [](const FadeEvt& x, const FadeEvt& y) { return x.start < y.start; });
            Rng rc(HashSeed(cfg.seed, RK_BG_CHRONIC, static_cast<uint64_t>(T.ne[L.a].id), static_cast<uint64_t>(T.ne[L.b].id)));
            double u1 = rc.U(), u2 = rc.U();
            if (u1 < C.chronicShare)
            {
                s.chronic = C.chronicMinDb + u2 * (C.chronicMaxDb - C.chronicMinDb);
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"chronic_attenuation\",\"target\":\"" << L.id << "\",\"t0\":0,\"t1\":" << simS
                   << ",\"params\":{\"extra_db\":" << Fmt(s.chronic, 1) << "},\"affected_ne_ids\":[" << T.ne[L.a].id << ","
                   << T.ne[L.b].id << "],\"affected_link_ids\":[\"" << L.id << "\"],\"root_ne_ids\":[],\"root_link_ids\":[\""
                   << L.id << "\"]}";
                truthBg.push_back(os.str());
            }
        }
        // background nuisance alarms (calib alarms.rate_per_ne_day_by_key) and scheduled operations
        Rng ra(HashSeed(cfg.seed, RK_BG_ALARM, 1));
        // fix B8: when the calibration produces "created" itself (rate or schedule),
        // background "started" must not auto-add a second one.
        bool calibCreated = C.alarmRate.count(kAlarmKeys[AK_CONFIG_CREATED]) > 0;
        for (auto& op : C.schedOps)
        {
            calibCreated = calibCreated || op.key == kAlarmKeys[AK_CONFIG_CREATED];
        }
        for (auto& kv : C.alarmRate)
        {
            int key = -1;
            for (int k = 0; k < AK_COUNT; ++k)
            {
                if (kv.first == kAlarmKeys[k])
                {
                    key = k;
                }
            }
            // state-driven keys are produced by the model itself; do not double count them.
            // fix B7: the list missed remote_comm_failure, mc_abc_lof (both raised
            // by the fade model), unit_power_up, eth_loss_of_carrier, sync_holdover, under voltage,
            // temperature and protection_switch, so these were ALSO injected as random NE-level
            // nuisance events (every key has one source) and misled both Magneton arms.  Every
            // table key the model raises is now skipped (only the config-backup pair is not
            // model-raised).
            if (key >= 0 && key != AK_CONFIG_BACKUP && key != AK_CONFIG_CREATED)
            {
                continue;
            }
            // fix B8: keys with a scheduled_ops entry already get their (92 %
            // in-slot) raises from the schedule below; the Poisson rate counts the same raises.
            bool scheduled = false;
            for (auto& op : C.schedOps)
            {
                scheduled = scheduled || op.key == kv.first;
            }
            if (scheduled)
            {
                continue;
            }
            if (SeqFollower(kv.first))
            {
                continue; // Phase 1 5.4: raised by the config backup sequence after each start
            }
            // realism v1 (0.7c): the writer copies a site-level event of an NE-scope
            // key onto every co-located NE (one NE per radio link end), i.e. k perfectly synchronised rows.
            // Now each event goes to ONE radio link end of the site (link_id), and the site draws k x the
            // per-NE rate so the per-NE rate stays the calibrated one.  The extra (k-1) x rate comes from the
            // site's own stream (sum of Poissons), so the draws of the original sequence `ra` do not move.
            const bool v1 = !cfg.legacy;
            const bool neScope = v1 && IsNeScope(kv.first);
            const uint64_t kh = StrHash(kv.first);
            const Quant& q = C.alarmDur[kv.first];
            const bool devScoped = v1 && DevW(kv.first, "") >= 0;
            // [INT fix of TE 6.4] the 6.4 background power cycles already carry the unit_power_up_32004 rate (they
            // raise AK_POWER_FAIL, written as 32004 in the net_b / net_c / net_d styles): its free Poisson events are
            // dropped after all of their draws (no random stream moves), as [TM] 10.10 does
            const bool pu32004Dup = v1 && kv.first == "unit_power_up_32004" && RealismOn("6.4");
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                int n = ra.Poisson(kv.second * simS / 86400.0);
                const uint64_t sid = static_cast<uint64_t>(T.ne[i].id);
                const int k = (v1 && !siteRadio.empty()) ? static_cast<int>(siteRadio[i].size()) : 0;
                Rng rx(HashSeed(cfg.seed, RK_BG_SITE, sid, kh));
                const int nx = (neScope && k >= 2) ? rx.Poisson(kv.second * (k - 1) * simS / 86400.0) : 0;
                // Phase 1 5.3: device-scoped rate.  The original draws above stay (no stream moves); each event is
                // kept with probability f (or f > 1: extra events from the site's RK_BG_DEV stream), f = target /
                // original mean, target = rate x sum of the per-end device factors (NE-scope) or their mean (radio /
                // other scopes, one end per event); the event goes to one end, drawn by the factors.
                std::vector<int> ends;
                std::vector<double> wEnd;
                double f = 1;
                Rng rd(HashSeed(cfg.seed, RK_BG_DEV, sid, kh));
                int nDev = 0;
                if (devScoped)
                {
                    if (k > 0)
                    {
                        ends = siteRadio[i];
                    }
                    else
                    {
                        ends.push_back(-1);
                    }
                    double sw = 0;
                    for (int l : ends)
                    {
                        wEnd.push_back(DevW(kv.first, EndDev(static_cast<int>(i), l)));
                        sw += wEnd.back();
                    }
                    const double m0 = neScope ? std::max(1, k) : 1;
                    f = (neScope ? sw : sw / static_cast<double>(ends.size())) / m0;
                    if (f > 1)
                    {
                        nDev = rd.Poisson((f - 1) * m0 * kv.second * simS / 86400.0);
                    }
                    bgDevSites += sw > 0 ? 1 : 0;
                }
                for (int j = 0; j < n + nx + nDev; ++j)
                {
                    if (devScoped && j < n + nx && f < 1 && rd.U() >= f)
                    {
                        ++bgDevDropped;
                        if (j < n)
                        {
                            ra.U(); // keep the original stream aligned (time and duration draws)
                            if (q.Ok())
                            {
                                ra.U();
                            }
                        }
                        else
                        {
                            rx.U();
                            if (q.Ok())
                            {
                                rx.U();
                            }
                        }
                        continue;
                    }
                    if (j >= n + nx)
                    {
                        PendAlarm p;
                        p.t = static_cast<int64_t>(rd.U() * simS);
                        p.dur = q.Ok() ? static_cast<int64_t>(q.At(rd.U())) : 0;
                        p.ne = static_cast<int>(i);
                        p.key = key;
                        p.keyStr = kv.first;
                        p.pairCreated = !calibCreated && !SeqOn();
                        DrawAlarmState(p, HashSeed(cfg.seed, RK_BG_STATE, sid, kh, 7000003ULL + static_cast<uint64_t>(j)));
                        double tw = 0;
                        for (double w : wEnd)
                        {
                            tw += w;
                        }
                        double u = rd.U() * tw, acc = 0;
                        for (size_t e = 0; e < ends.size(); ++e)
                        {
                            acc += wEnd[e];
                            if (u <= acc && wEnd[e] > 0)
                            {
                                p.link = ends[e];
                                break;
                            }
                        }
                        if (RadioScopeNoEnd(kv.first, k) || pu32004Dup)
                        {
                            continue; // [TM] 10.10; [INT] TE 6.4 no double count of 32004 power-ups
                        }
                        ++bgDevAdded;
                        pendAlarms.push_back(p);
                        continue;
                    }
                    PendAlarm p;
                    if (j < n)
                    {
                        p.t = static_cast<int64_t>(ra.U() * simS);
                        p.dur = q.Ok() ? static_cast<int64_t>(q.At(ra.U())) : 0;
                    }
                    else
                    {
                        p.t = static_cast<int64_t>(rx.U() * simS);
                        p.dur = q.Ok() ? static_cast<int64_t>(q.At(rx.U())) : 0;
                    }
                    p.ne = static_cast<int>(i);
                    p.key = key;
                    p.keyStr = kv.first;
                    p.pairCreated = !calibCreated;
                    if (v1)
                    {
                        DrawAlarmState(p, HashSeed(cfg.seed, RK_BG_STATE, sid, kh, static_cast<uint64_t>(j)));
                        if (neScope && k > 0)
                        {
                            p.link = siteRadio[i][HashSeed(cfg.seed, RK_BG_SITE, sid, kh, 1000003ULL + static_cast<uint64_t>(j)) %
                                                  static_cast<uint64_t>(k)];
                        }
                        if (devScoped && k > 0)
                        {
                            // 5.3: the end is drawn by the device factors (only ends whose device raises the key)
                            double tw = 0;
                            for (double w : wEnd)
                            {
                                tw += w;
                            }
                            double u = rd.U() * tw, acc = 0;
                            for (size_t e = 0; e < ends.size(); ++e)
                            {
                                acc += wEnd[e];
                                if (u <= acc && wEnd[e] > 0)
                                {
                                    p.link = ends[e];
                                    break;
                                }
                            }
                        }
                        if (SeqOn())
                        {
                            p.pairCreated = false; // 5.4: the sequence raises "created"
                        }
                    }
                    if (RadioScopeNoEnd(kv.first, k) || pu32004Dup)
                    {
                        continue; // [TM] 10.10; [INT] TE 6.4 no double count of 32004 power-ups
                    }
                    pendAlarms.push_back(p);
                }
            }
        }
        for (auto& op : C.schedOps)
        {
            // fix B8: was AK_CONFIG_BACKUP for every non-table key, so each of the
            // 6 Network A scheduled keys (1156, 1159, 1150, 1151, 1157, 2300) also auto-added a
            // "backup created" 20 s later (created ~ 3-7x started).
            int key = -1;
            for (int k = 0; k < AK_COUNT; ++k)
            {
                if (op.key == kAlarmKeys[k])
                {
                    key = k;
                }
            }
            // realism v1 (0.7b): the scheduled pattern is kept (period, phase, jitter, share per NE), but
            //  - a cycle is active only with the calibrated cycles_active_share (share_ne is the share of
            //    NEs raising in an ACTIVE cycle; e.g. Network B remote comm failure 0.43, not every hour);
            //  - each raise sits on ONE radio link end (link_id), and every radio link end of a site (one
            //    Insight NE each) draws on its own, so the per-NE share is the calibrated one; the first
            //    end uses the original draws of `ra`, the further ends the site's own stream;
            //  - STATE and duration from duration_s_by_key (Network B: 100 % CLEARED, 0 s) instead of EVENT;
            //  - StepNeAlarms skips the raise while the state machine holds the same alarm there.
            // Inactive cycles still consume their `ra` draws, so later cycles keep the original draws.
            const bool v1 = !cfg.legacy;
            const uint64_t kh = StrHash(op.key);
            int64_t per = std::max<int64_t>(60, static_cast<int64_t>(op.period));
            // Phase 1 5.4: a non-first step of the config backup sequence is raised by the sequence only.  Its
            // `ra` draws are still made (other ops keep their draws), nothing is pushed.
            const bool follower = SeqFollower(op.key);
            // Phase 1 5.3: device-scoped share per link end (share x device factor, own stream per cycle/end)
            const bool devScoped = v1 && DevW(op.key, "") >= 0;
            auto pushSched = [&](PendAlarm p, int link, uint64_t cyc) {
                p.sched = true;
                p.link = link;
                DrawAlarmState(p, HashSeed(cfg.seed, RK_SCHED_STATE, kh, cyc, static_cast<uint64_t>(T.ne[p.ne].id) * 4099ULL +
                                                                                   static_cast<uint64_t>(link + 1)));
                pendAlarms.push_back(p);
            };
            for (int64_t t = 0; t < simS; ++t)
            {
                if (((Epoch(t) - static_cast<int64_t>(op.phase)) % per + per) % per != 0)
                {
                    continue;
                }
                const uint64_t cyc = static_cast<uint64_t>((Epoch(t) - static_cast<int64_t>(op.phase)) / per);
                bool active = true;
                if (v1 && op.active < 1.0)
                {
                    Rng rc(HashSeed(cfg.seed, RK_SCHED, kh, cyc));
                    active = rc.U() < op.active;
                }
                for (size_t i = 0; i < T.ne.size(); ++i)
                {
                    if (v1 && (follower || devScoped))
                    {
                        if (ra.U() < op.share)
                        {
                            ra.U(); // original draws consumed, decision below
                        }
                        if (follower || !active)
                        {
                            continue;
                        }
                        std::vector<int> ends = siteRadio[i];
                        if (ends.empty())
                        {
                            ends.push_back(-1);
                        }
                        Rng rs(HashSeed(cfg.seed, RK_BG_DEV, kh, cyc, static_cast<uint64_t>(T.ne[i].id) + 7));
                        for (int l : ends)
                        {
                            const double sh = std::min(1.0, op.share * DevW(op.key, EndDev(static_cast<int>(i), l)));
                            const double u = rs.U(), uj = rs.U();
                            if (u < sh)
                            {
                                PendAlarm p;
                                p.t = t + static_cast<int64_t>(uj * op.jitter);
                                p.ne = static_cast<int>(i);
                                p.key = key;
                                p.keyStr = op.key;
                                p.dur = 0;
                                p.pairCreated = !calibCreated && !SeqOn();
                                pushSched(p, l, cyc);
                                ++schedDev;
                            }
                        }
                        continue;
                    }
                    if (ra.U() < op.share)
                    {
                        PendAlarm p;
                        p.t = t + static_cast<int64_t>(ra.U() * op.jitter);
                        p.ne = static_cast<int>(i);
                        p.key = key;
                        p.keyStr = op.key;
                        p.dur = 0;
                        p.pairCreated = !calibCreated && !(v1 && SeqOn());
                        if (!v1)
                        {
                            pendAlarms.push_back(p);
                        }
                        else if (active)
                        {
                            pushSched(p, siteRadio[i].empty() ? -1 : siteRadio[i][0], cyc);
                        }
                    }
                    if (v1 && active && siteRadio[i].size() >= 2)
                    {
                        Rng re(HashSeed(cfg.seed, RK_SCHED, kh, cyc, static_cast<uint64_t>(T.ne[i].id) + 1));
                        for (size_t e = 1; e < siteRadio[i].size(); ++e)
                        {
                            if (re.U() < op.share)
                            {
                                PendAlarm p;
                                p.t = t + static_cast<int64_t>(re.U() * op.jitter);
                                p.ne = static_cast<int>(i);
                                p.key = key;
                                p.keyStr = op.key;
                                p.dur = 0;
                                p.pairCreated = !calibCreated && !SeqOn();
                                pushSched(p, siteRadio[i][e], cyc);
                            }
                        }
                    }
                }
            }
        }
        TdWarpPend(); // [TD] 5.7
        std::sort(pendAlarms.begin(), pendAlarms.end(), [](const PendAlarm& x, const PendAlarm& y) { return x.t < y.t; });
    }

    // ------------------------------------------------------------------ fault footprints (truth)
    void AddNodeDown(Fault& f, int n)
    {
        f.affNe.insert(n);
        for (int l : T.ne[n].links)
        {
            f.affLink.insert(l);
            f.affNe.insert(T.lk[l].a == n ? T.lk[l].b : T.lk[l].a);
        }
        for (int x : T.Subtree(n))
        {
            f.affNe.insert(x);
        }
    }

    void AddLinkDown(Fault& f, int l, bool withSubtree)
    {
        f.affLink.insert(l);
        f.affNe.insert(T.lk[l].a);
        f.affNe.insert(T.lk[l].b);
        int ch = T.TreeChild(l);
        if (withSubtree && ch >= 0)
        {
            for (int x : T.Subtree(ch))
            {
                f.affNe.insert(x);
            }
        }
    }

    int AltFirstLink(int src, int dst, int avoid) // first link of the cheapest path src->dst avoiding a link
    {
        const int N = static_cast<int>(T.ne.size());
        std::vector<double> dist(N, 1e18);
        std::vector<int> via(N, -1);
        using P = std::pair<double, int>;
        std::priority_queue<P, std::vector<P>, std::greater<P>> pq;
        dist[src] = 0;
        pq.push({0, src});
        while (!pq.empty())
        {
            auto [d, x] = pq.top();
            pq.pop();
            if (d > dist[x])
            {
                continue;
            }
            for (int l : T.ne[x].links)
            {
                if (l == avoid)
                {
                    continue;
                }
                int y = T.lk[l].a == x ? T.lk[l].b : T.lk[l].a;
                double nd = d + T.lk[l].weight;
                if (nd < dist[y])
                {
                    dist[y] = nd;
                    via[y] = l;
                    pq.push({nd, y});
                }
            }
        }
        if (via[dst] < 0)
        {
            return -1;
        }
        // walk back to the first hop from src
        int x = dst, first = -1;
        while (x != src)
        {
            int l = via[x];
            first = l;
            x = T.lk[l].a == x ? T.lk[l].b : T.lk[l].a;
        }
        return first;
    }

    void Footprint(Fault& f)
    {
        const std::string& id = f.id;
        auto cars = [&](int l) {
            std::vector<int> v;
            for (int k = 0; k < T.lk[l].nCar; ++k)
            {
                if (f.car < 0 || f.car == k)
                {
                    v.push_back(k);
                }
            }
            return v;
        };
        (void)cars;
        if (id == "P-1")
        {
            f.rootLink.insert(f.link);
            const Lk& L = T.lk[f.link];
            bool lof = f.D("depth_db") >= (L.designedRsl - L.rxThr) - 1;
            AddLinkDown(f, f.link, lof && f.car < 0);
        }
        else if (id == "P-2")
        {
            f.rootNe.insert(f.ne);
            AddNodeDown(f, f.ne);
        }
        else if (id == "P-3" || id == "P-9" || id == "P-10")
        {
            f.rootNe.insert(f.ne);
            f.affNe.insert(f.ne);
            if (id == "P-3")
            {
                for (int x = f.ne; x >= 0; x = T.ne[x].father)
                {
                    f.affNe.insert(x);
                    if (T.ne[x].treeLink >= 0)
                    {
                        f.affLink.insert(T.ne[x].treeLink);
                    }
                }
            }
            else
            {
                for (int x : T.Subtree(f.ne))
                {
                    f.affNe.insert(x);
                }
                for (int l : T.ne[f.ne].links)
                {
                    f.affLink.insert(l);
                }
            }
        }
        else if (id == "P-4" || id == "P-11")
        {
            f.rootLink.insert(f.link);
            AddLinkDown(f, f.link, true);
        }
        else if (id == "P-5" || id == "P-12" || id == "P-15" || id == "P-16")
        {
            f.rootLink.insert(f.link);
            f.affLink.insert(f.link);
            f.affNe.insert(T.lk[f.link].a);
            f.affNe.insert(T.lk[f.link].b);
        }
        else if (id == "P-6")
        {
            const Lk& L = T.lk[f.link];
            f.tSwitch = f.t1Given ? f.t0 + (f.t1 - f.t0) / 2 : std::min(simS - 1, f.t0 + 900);
            if (L.protection == "1+1" && L.nCar >= 2)
            {
                f.backupLink = f.link;
                f.notes.push_back("1+1 link: standby carrier 2 degraded, carrier 1 fails at switch");
            }
            else
            {
                f.backupLink = AltFirstLink(f.fromNe, f.toNe, f.link);
                if (f.backupLink < 0)
                {
                    Die("fault '" + f.spec + "': P-6 needs an alternative path (link is a bridge)");
                }
            }
            f.rootLink.insert(f.link);
            f.rootLink.insert(f.backupLink);
            AddLinkDown(f, f.link, true);
            AddLinkDown(f, f.backupLink, false);
        }
        else if (id == "P-7")
        {
            f.rootNe.insert(f.ne);
            AddNodeDown(f, f.ne);
            for (int c : T.ne[f.ne].children)
            {
                AddNodeDown(f, c);
            }
        }
        else if (id == "P-13")
        {
            f.rootNe.insert(f.ne);
            f.affNe.insert(f.ne);
            for (int l : T.ne[f.ne].links)
            {
                f.affNe.insert(T.lk[l].a == f.ne ? T.lk[l].b : T.lk[l].a);
            }
        }
        else if (id == "P-14")
        {
            FootprintP14(f);
        }
        else if (id == "P-17")
        {
            TeP17Mode(f); // [TE] 6.6 mode=mix: draw the mode first
            f.rootLink.insert(f.link);
            f.rootNe.insert(f.fromNe);
            std::string m = f.S("mode");
            // fix B13: pa_off silences the transmitter of every carrier, the hop
            // drops and so does management below it, but the subtree was left out of
            // affected_ne_ids (truth metadata only; the scorer uses the roots).
            AddLinkDown(f, f.link, (m == "dead" || m == "reboot" || m == "pa_off" || m == "rx") && f.car < 0); // [TE] rx
        }
        else if (id == "P-18")
        {
            if (f.S("scope") == "ne")
            {
                f.rootNe.insert(f.ne);
                f.affNe.insert(f.ne);
            }
            else
            {
                for (int x : f.groupNes)
                {
                    f.rootNe.insert(x);
                    f.affNe.insert(x);
                }
            }
        }
        else if (id == "P-19")
        {
            if (f.tk == TK_NODE)
            {
                f.rootNe.insert(f.ne);
                f.affNe.insert(f.ne);
                if (T.ne[f.ne].isCore)
                {
                    for (size_t i = 0; i < T.ne.size(); ++i)
                    {
                        f.affNe.insert(static_cast<int>(i));
                    }
                }
            }
            else
            {
                f.rootLink.insert(f.link);
                f.rootNe.insert(f.fromNe);
                AddLinkDown(f, f.link, true);
            }
        }
        else if (id == "N-1" || id == "N-5")
        {
            f.rootLink.insert(f.link);
            AddLinkDown(f, f.link, true);
            f.subtreeNes = T.Subtree(T.TreeChild(f.link) >= 0 ? T.TreeChild(f.link) : f.toNe);
        }
        else if (id == "N-2")
        {
            f.rootLink.insert(f.link);
            f.affLink.insert(f.link);
            f.subtreeNes = T.Subtree(T.TreeChild(f.link));
            for (int x : f.subtreeNes)
            {
                f.affNe.insert(x);
            }
        }
        else if (id == "N-4")
        {
            for (int x : f.groupNes)
            {
                f.rootNe.insert(x);
                AddNodeDown(f, x);
            }
        }
        else if (id == "N-6")
        {
            // no root cause; participants are added at run time
        }
        else if (id == "P-26" || id == "P-27")
        {
            TgFootprint(f); // [TG] C1 / C2
        }
        else if (id == "P-28" || id == "P-29")
        {
            FootprintTH(f); // [TH]
        }
    }

    void FootprintP14(Fault& f)
    {
        f.rootNe.insert(f.ne);
        if (!T.ne[f.ne].hasLatLon)
        {
            Die("fault '" + f.spec + "': P-14 centre NE has no coordinates");
        }
        f.cx = nx[f.ne];
        f.cy = ny[f.ne];
        std::string kind = f.S("kind");
        double R = f.D("radius_km"), dep = f.D("depth_db"), v = f.D("speed_kmh") / 3600.0;
        if (kind == "rain" || kind == "storm")
        {
            int nc = kind == "storm" ? 3 : 1;
            for (int i = 0; i < nc; ++i)
            {
                Cell c;
                double h = f.rng.U() * 2 * kPi;
                double off = i == 0 ? 0 : R * (0.5 + f.rng.U());
                double ho = f.rng.U() * 2 * kPi;
                c.x0 = f.cx + off * std::cos(ho);
                c.y0 = f.cy + off * std::sin(ho);
                c.vx = v * std::cos(h);
                c.vy = v * std::sin(h);
                c.radius = kind == "storm" ? R * 1.5 : R;
                c.depth = dep;
                f.cells.push_back(c);
            }
            // footprint: links with >= 3 dB at some time (60-s sampling of the track)
            for (int64_t t = f.t0; t < std::min(simS, f.t1); t += 60)
            {
                for (size_t l = 0; l < T.lk.size(); ++l)
                {
                    if (T.lk[l].isRadio && CellAtt(f, static_cast<int>(l), t) >= 3.0)
                    {
                        f.affLink.insert(static_cast<int>(l));
                        f.affNe.insert(T.lk[l].a);
                        f.affNe.insert(T.lk[l].b);
                        if (CellAtt(f, static_cast<int>(l), t) >= dep / 2)
                        {
                            f.rootLink.insert(static_cast<int>(l));
                        }
                    }
                }
            }
        }
        if (kind == "temp" || kind == "mains" || kind == "storm")
        {
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                if (T.ne[i].hasLatLon && std::hypot(nx[i] - f.cx, ny[i] - f.cy) <= R)
                {
                    f.envNes.push_back(static_cast<int>(i));
                }
            }
        }
        if (kind == "temp")
        {
            for (int x : f.envNes)
            {
                f.affNe.insert(x);
            }
        }
        if (kind == "mains")
        {
            for (int x : f.envNes)
            {
                if (T.ne[x].hasGen)
                {
                    f.affNe.insert(x);
                }
                else
                {
                    AddNodeDown(f, x);
                }
            }
        }
        if (kind == "storm")
        {
            // [ASM] mains dips during a storm: NEs without generator in the radius, p=0.3, 60-600 s
            int64_t dur = std::min(simS, f.t1) - f.t0;
            for (int x : f.envNes)
            {
                if (T.ne[x].hasGen || f.rng.U() >= 0.3)
                {
                    continue;
                }
                int64_t s = f.t0 + static_cast<int64_t>(f.rng.U() * dur / 2);
                int64_t e = s + 60 + static_cast<int64_t>(f.rng.U() * 540);
                f.neOutages.push_back({x, {s, e}});
                AddNodeDown(f, x);
            }
        }
    }

    double CellAtt(const Fault& f, int l, int64_t t) const
    {
        double tt = static_cast<double>(t - f.t0);
        double endT = static_cast<double>(std::min(simS, f.t1) - f.t0);
        double env = std::min({1.0, (tt + 1) / 600.0, std::max(0.0, (endT - tt) / 600.0)});
        double fs = std::pow(std::max(1.0, T.lk[l].freqMhz / 1000.0) / C.freqScaleRefGhz, C.rainFreqExp);
        double att = 0;
        for (const auto& c : f.cells)
        {
            double x = c.x0 + c.vx * tt, y = c.y0 + c.vy * tt;
            double r = DistToLink(x, y, l);
            if (r < 3 * c.radius)
            {
                att += c.depth * env * std::exp(-(r / c.radius) * (r / c.radius)) * fs;
            }
        }
        return att;
    }

    // ==========================================================================================================
    // [TH] realism v2 new fault categories.
    //  C3 = P-28 TDM circuit endpoint fault.  Alarm-only TDM overlay: the circuit inventory (one circuit per radio
    //       link whose both ends are IP-20N / IP-20G) is built only when a P-28 fault is present.  The attachment
    //       circuit at end a fails (kind=ais: upstream equipment sends AIS into a's E1 input; kind=los: E1 loss of
    //       signal at a's port): a raises tdm_ais (2012) / 2016 LOS on the E1 port of that circuit, the far end
    //       raises tdm_lof (2009, loss of frames on the TDM service) lag_s later (CESoPSN L-bit semantics).  Radio,
    //       ACM, routing, flows, DCN and sync are untouched (no packets, no PM change: identical at both fidelities).
    //       Truth root = NE a (root_link_ids empty).
    //  C4 = P-29 modulation instability.  One-sided MSE excursions (dwell <= 9 s, then >= 2 s calm) on the
    //       receiving carrier-direction(s) of an Adaptive radio hop drive the ACM loop through ~130 profile switches
    //       per 15 min at nominal level; the peak is capped below mseReq[1] (no SES / LOF) and the 10-s Radio signal
    //       degrade debounce never completes (silent in Insight).  Truth root = the hop.
    //       mech=config (default: an ACM configuration fault, not R-15 with a duty cycle): the storming
    //       receiver's ACM thresholds sit margin_db above its calm MSE with hysteresis hyst_db (low margin / too
    //       small a hysteresis), so small MSE bursts (+0.3..+6 dB, the real one-sided storm-bin spread) switch the
    //       profile on any hop; the switch decision is re-run with the shifted thresholds (ThAcmLoop, one hook
    //       after the ACM loop of StepRF).  mech=burst: the hop's own thresholds, the bursts rise above them
    //       (an intermittent-interference variant; the MSE rise then grows with the hop's margin).
    //  C4b = chronic ACM-storm background (real storms are 93 % chronic; without them
    //       a P-29 hop would be the only varying link).  A share of radio links (model.c4b.link_share) storms on and off all run long with the C4 mech=config machinery (silent, PM only);
    //       truth BG kind "chronic_acm_storm" (standing: make_cases never targets it) plus one "acm_storm" per episode.
    // C3 / C4 are off under --legacy=1 and with --realismSkip=C3 / C4 (the fault is then rejected); runs without a
    // P-28 / P-29 fault are untouched by them.  C4b is off under --legacy=1, --background=0 and --realismSkip=C4b.
    // Own streams RK_TH_TDM / RK_TH_ACM / RK_TH_ACM_BG.  Calibration keys model.c3.* / model.c4.* / model.c4b.* (built-in
    // defaults = the fits).
    // ==========================================================================================================
    struct ThRun
    {
        Rng rng;
        // C3
        std::vector<int> circuits; // TDM circuit inventory: radio links with both ends IP-20N / IP-20G
        std::vector<int> portA, portB; // E1 port number of each circuit end (k-th circuit of the NE -> E1-1.k)
        std::vector<int> fLinks;   // circuits of this fault: the target a-b, then the fan-out tails at a
        std::vector<int> farNe;    // service (far) end of each circuit
        std::vector<int64_t> lag;  // service-alarm lag per circuit (s)
        long rows = 0;
        std::string mode, cause;
        int64_t holdS = 0;
        int hits = 0;
        // C4
        std::vector<int> cds;                                     // storming carrier-directions
        std::vector<int64_t> endAt, nextAt, esEnd;               // excursion end, next start, forced-ES end
        std::vector<double> ovs, lastRise, cap;                  // overshoot of the current excursion, rise, peak cap
        std::vector<int> lastProf;                                // profile after the previous second
        std::vector<long> sw, exc, esN, sec;                      // switches, excursions, ES bursts, excursion seconds
        std::map<int, std::vector<int>> binSw;                    // bin -> switches per storming carrier-direction
        double rate = 0, dwell = 0, ovsMean = 0, esP = 0, esLen = 0, gapMin = 0, gapMean = 0;
        int dwellMax = 9;
        bool config = false;         // mech=config: shifted ACM thresholds on the storming carrier-directions
        double margin = 0, hyst = 0; // mech=config: calm-MSE margin to the top-profile threshold, hysteresis (dB)
        std::vector<double> shift;   // per storming carrier-direction: ACM threshold shift (dB, <= 0)
    };
    std::map<int, ThRun> thRun; // fault idx -> state
    // C4 mech=config: ACM threshold shift / hysteresis of carrier-direction i for second t (set by ApplyC4 before
    // StepRF; empty unless a P-29 mech=config fault exists, so every other run skips the hook)
    struct ThAcm
    {
        double shift = 0, hyst = 0;
        int prev = -1;  // profile at the end of the previous second
        int64_t t = -1; // second this entry applies to
    };
    std::vector<ThAcm> thAcm;

    static bool ThTdmDev(const std::string& d)
    {
        return d == "IP-20N" || d == "IP-20G";
    }

    // [TH-TC] C4 needs carriers whose ACM loop adapts.  Base source: every radio carrier adapts (links.csv
    // acm_mode = Adaptive).  When track TC's step 3.1 (Fixed carriers never shift) is merged, return TC's mode of
    // carrier k of link l here (true only for Adaptive): Fixed carriers are left out of the storm, and a target
    // with no Adaptive carrier is rejected.  TC's field is per link (Lk::acmFixed, Fixed or Regular script):
    //     return T.lk[l].isRadio && !T.lk[l].acmFixed;
    bool ThAdaptive(int l, int k) const
    {
        (void)k;
        return T.lk[l].isRadio && !T.lk[l].acmFixed; // [INT] after the TC merge (3.1): Fixed / Regular never shift
    }

    void ThKeyCheck(const Fault& f, const std::string& key) const
    {
        if (catScopeLoaded && !catScope.count(key))
        {
            Die("fault '" + f.spec + "': alarm key " + key + " is not in the alarm catalog");
        }
    }

    void FootprintTH(Fault& f)
    {
        const bool c3 = f.id == "P-28";
        const std::string step = c3 ? "C3" : "C4";
        const bool stepOn = c3 ? RealismOn("C3") : RealismOn("C4"); // [INT] literal ids (pipeline bisect regex)
        if (!stepOn)
        {
            Die("fault '" + f.spec + "': " + f.id + " is realism step " + step + " (off under --legacy=1 and --realismSkip=" + step + ")");
        }
        ThRun& R = thRun[f.idx];
        R.rng = Rng(HashSeed(cfg.seed, c3 ? RK_TH_TDM : RK_TH_ACM, static_cast<uint64_t>(f.idx), StrHash(f.spec)));
        if (c3)
        {
            FootprintC3(f, R);
        }
        else
        {
            FootprintC4(f, R);
        }
    }

    void FootprintC3(Fault& f, ThRun& R)
    {
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            const Lk& L = T.lk[l];
            if (L.isRadio && ThTdmDev(EndDev(L.a, static_cast<int>(l))) && ThTdmDev(EndDev(L.b, static_cast<int>(l))))
            {
                R.circuits.push_back(static_cast<int>(l));
            }
        }
        // E1 port of each circuit end: the k-th circuit of an NE in links.csv order is its E1-1.k (TDM-LIC slot 1;
        // catalog interface mask EN-N.N).  The writer can derive the same port from links.csv + nodes.csv.
        std::map<int, int> nPort;
        for (int l : R.circuits)
        {
            R.portA.push_back(++nPort[T.lk[l].a]);
            R.portB.push_back(++nPort[T.lk[l].b]);
        }
        if (f.tk != TK_LINK || std::find(R.circuits.begin(), R.circuits.end(), f.link) == R.circuits.end())
        {
            Die("fault '" + f.spec + "': P-28 needs a radio link a-b whose both ends are IP-20N or IP-20G (links.csv device_type_a/z)");
        }
        // [DATA] Network A TDM events; [INF] where a quantile was interpolated
        const double holdShare = C.Num("model.c3.hold_share", 0.31, "[DATA] C3: share of NE episodes that last > 0 s");
        const Quant qLag = C.Q("model.c3.lag_s", Quant::From({{0, 0}, {0.52, 0}, {0.53, 1}, {0.84, 1}, {0.9, 6}, {0.92, 10}, {1, 60}}),
                               "[DATA] C3: cross-end lag 0 s in 52 %, p84 1 s, p90 6 s, p92 10 s");
        const Quant qHits = C.Q("model.c3.hits", Quant::From({{0, 1}, {0.6, 1}, {0.9, 3}, {0.98, 8}, {1, 20}}),
                                "[DATA] C3: rows per NE episode p50 1, p90 3 (event rows p50 3, p90 8)");
        const Quant qGap = C.Q("model.c3.gap_s", Quant::From({{0, 1}, {0.1, 1}, {0.5, 24}, {0.9, 789}, {1, 1799}}),
                               "[INF] C3: row gap within an NE episode (< 1800-s merge gap; event dur p50 1 / p90 1478 s, rows p50 3 / p90 8)");
        const Quant qHold = C.Q("model.c3.hold_s", Quant::From({{0, 1}, {0.3, 60}, {0.68, 1065}, {0.9, 2600}, {1, 5523}}),
                                "[INF] C3: lasting NE episodes (NE dur p90 1065 s overall = p68 of the lasting ones, event max 5523 s)");
        const Quant qFan = C.Q("model.c3.fanout", Quant::From({{0, 0}, {0.828, 0}, {0.829, 1}, {0.914, 1}, {0.915, 2}, {0.971, 2},
                                                               {0.972, 3}, {0.985, 3}, {0.986, 4}, {1, 4}}),
                               "[DATA] C3: NEs per event (mostly 2) -> extra tail circuits at the hub");
        // draws in a fixed order (own stream, fault-local)
        const double uMode = R.rng.U(), uFan = R.rng.U(), uHits = R.rng.U(), uHold = R.rng.U();
        const std::string kind = f.S("kind");
        R.mode = f.S("mode");
        if (kind == "los")
        {
            R.mode = "hold"; // LOS on TDM-LIC lasts (catalog p50 23 h, 13.6 % RAISED)
        }
        else if (R.mode == "auto")
        {
            R.mode = uMode < holdShare ? "hold" : "hit";
        }
        R.cause = kind == "los" ? "e1_los" : "upstream_ais";
        std::vector<int> tails;
        for (int l : R.circuits)
        {
            if (l != f.link && (T.lk[l].a == f.fromNe || T.lk[l].b == f.fromNe))
            {
                tails.push_back(l);
            }
        }
        for (size_t i = tails.size(); i > 1; --i)
        {
            std::swap(tails[i - 1], tails[std::min(i - 1, static_cast<size_t>(R.rng.U() * static_cast<double>(i)))]);
        }
        int nFan = f.D("fanout") >= 0 ? static_cast<int>(std::lround(f.D("fanout"))) : static_cast<int>(std::lround(qFan.At(uFan)));
        nFan = std::max(0, std::min(nFan, static_cast<int>(tails.size())));
        R.fLinks.push_back(f.link);
        for (int i = 0; i < nFan; ++i)
        {
            R.fLinks.push_back(tails[static_cast<size_t>(i)]);
        }
        for (int l : R.fLinks)
        {
            R.farNe.push_back(T.lk[l].a == f.fromNe ? T.lk[l].b : T.lk[l].a);
            const double u = R.rng.U();
            R.lag.push_back(f.D("lag_s") >= 0 ? std::llround(f.D("lag_s")) : std::max<int64_t>(0, std::llround(qLag.At(u))));
        }
        const std::string portKey = kind == "los" ? "a2016_loss_of_signal_los_on_tdm_lic_tdm_port" : "tdm_ais";
        const std::string svcKey = "tdm_lof";
        ThKeyCheck(f, portKey);
        ThKeyCheck(f, svcKey);
        const int64_t win = std::max<int64_t>(1, std::min(simS, f.t1) - f.t0);
        auto add = [&](int ne, int l, const std::string& key, int64_t t, int64_t dur) {
            if (t >= simS)
            {
                return;
            }
            PendAlarm p;
            p.t = t;
            p.ne = ne;
            p.key = -1;
            p.keyStr = key;
            p.dur = dur;
            p.link = l;
            p.state = 1; // CLEARED after dur (0 = clear time = raise time, as 69 % of the real NE episodes)
            p.pairCreated = false;
            auto it = std::upper_bound(pendAlarms.begin(), pendAlarms.end(), p, [](const PendAlarm& a, const PendAlarm& b) { return a.t < b.t; });
            pendAlarms.insert(it, p);
            ++R.rows;
        };
        if (R.mode == "hold")
        {
            // kind=los: the E1 signal stays lost until the repair (t1; catalog LOS on TDM-LIC p50 23 h); kind=ais holds
            // for a drawn time (lasting NE episodes)
            const double d = f.D("dur_s");
            R.holdS = d > 0 ? std::min<int64_t>(win, std::llround(d))
                            : (d == 0 || kind == "los") ? win : std::min<int64_t>(win, std::max<int64_t>(1, std::llround(qHold.At(uHold))));
            R.hits = 1;
            for (size_t i = 0; i < R.fLinks.size(); ++i)
            {
                add(f.fromNe, R.fLinks[i], portKey, f.t0, R.holdS);
                add(R.farNe[i], R.fLinks[i], svcKey, f.t0 + R.lag[i], R.holdS);
            }
        }
        else
        {
            const int hits = f.D("hits") > 0 ? static_cast<int>(std::lround(f.D("hits"))) : std::max(1, static_cast<int>(std::lround(qHits.At(uHits))));
            int64_t h = f.t0;
            for (int j = 0; j < hits && h < f.t0 + win; ++j)
            {
                for (size_t i = 0; i < R.fLinks.size(); ++i)
                {
                    add(f.fromNe, R.fLinks[i], portKey, h, 0);
                    add(R.farNe[i], R.fLinks[i], svcKey, h + R.lag[i], 0);
                }
                ++R.hits;
                h += std::max<int64_t>(1, std::llround(qGap.At(R.rng.U())));
            }
        }
        // truth: the failing attachment circuit's end a is the root; the service ends and the circuits are affected
        f.rootNe.insert(f.fromNe);
        for (size_t i = 0; i < R.fLinks.size(); ++i)
        {
            f.affNe.insert(R.farNe[i]);
            f.affLink.insert(R.fLinks[i]);
        }
        // resolved parameters (truth params)
        f.p["mode"] = R.mode;
        f.p["fanout"] = std::to_string(nFan);
        f.p["lag_s"] = std::to_string(R.lag[0]);
        f.p["hits"] = std::to_string(R.hits);
        f.p["dur_s"] = std::to_string(R.holdS);
    }

    // C4 storm parameters: the fault's value when given (f != nullptr and >= 0), else model.c4.* (train fits);
    // per-case draws uRate / uOvs come from the caller's own stream.  The resolved values go to the truth params.
    void ThStormParams(ThRun& R, Fault* f, bool config, double uRate, double uOvs)
    {
        auto given = [&](const std::string& k) { return f ? f->D(k) : -1.0; };
        auto par = [&](const std::string& k, const std::string& ck, double fb, const std::string& src) {
            const double v = given(k);
            const double x = v >= 0 ? v : C.Num(ck, fb, src);
            if (f)
            {
                f->p[k] = Fmt(x, 6);
            }
            return x;
        };
        R.config = config;
        // per-case excursion rate (2 profile switches per excursion): real 15-min switch counts per storming direction
        const Quant qRate = C.QorNum("model.c4.rate_per_15min", Quant::From({{0, 45}, {0.1, 52}, {0.5, 64}, {0.9, 95}, {1, 125}}),
                                     "[DATA] Network E storm intervals: TX / RX switches per 15 min p10 105 / 103, p50 133 / 122, "
                                     "p90 220 / 168 = ~2 per excursion (tails [INF])");
        R.rate = std::max(1.0, given("rate") >= 0 ? given("rate") : qRate.At(uRate));
        R.dwell = std::max(1.0, par("dwell_s", "model.c4.dwell_s", 5, "[ASM] mean excursion length (geometric, truncated at dwell_max_s)"));
        // per-case mean overshoot above the switching threshold (exponential, truncated at 3x mean): the storm-bin MSE
        // spread is ~ noise range 1.5 + margin 1 + 3 x mean -> real Network E storm-bin spread p50 4.8 / p90 14.4 dB
        const Quant qOvs = C.Q("model.c4.overshoot_db", Quant::From({{0, 0.4}, {0.5, 1.0}, {0.9, 4.2}, {1, 6.0}}),
                               "[INF] Network E storm-bin MSE spread p50 4.8 / p90 14.4 dB (spread ~ 2.5 + 3 x mean)");
        R.ovsMean = std::max(0.1, given("overshoot_db") >= 0 ? given("overshoot_db") : qOvs.At(uOvs));
        R.esP = std::max(0.0, par("es_p", "model.c4.es_p", 0.0008,
                                  "[DATA] ES > 0 in 3-7 % of nominal storm bins -> ~5 % at 65 excursions / 15 min"));
        if (config)
        {
            R.margin = std::max(0.0, par("margin_db", "model.c4.margin_db", 1.0,
                                         "[ASM] calm-MSE margin to the misconfigured top-profile ACM threshold (no real field)"));
            R.hyst = std::max(0.0, par("hyst_db", "model.c4.hyst_db", 0.0, "[ASM] ACM up-shift hysteresis of the misconfigured hop"));
        }
        else if (f)
        {
            f->p.erase("margin_db");
            f->p.erase("hyst_db");
        }
        if (f)
        {
            f->p["rate"] = Fmt(R.rate, 6);
            f->p["overshoot_db"] = Fmt(R.ovsMean, 6);
        }
        R.dwellMax = static_cast<int>(C.Num("model.c4.dwell_max_s", 9, "[INF] < 10-s Radio signal degrade debounce (silent in Insight)"));
        R.gapMin = C.Num("model.c4.gap_min_s", 2, "[INF] calm seconds after each excursion (resets the degrade debounce)");
        R.esLen = C.Num("model.c4.es_len_s", 12, "[INF] ES seconds per ES storm bin, mean 12.8 to 24 s");
        R.dwellMax = std::max(1, std::min(R.dwellMax, 9));
        const double q = 1.0 / R.dwell;
        double eDwell = 0, pk = q, mass = 0;
        for (int k = 1; k <= R.dwellMax; ++k)
        {
            const double pr = k < R.dwellMax ? pk : 1.0 - mass;
            eDwell += pr * k;
            mass += pk;
            pk *= 1 - q;
        }
        R.gapMean = std::max(0.5, 900.0 / R.rate - eDwell - R.gapMin);
    }

    // C4 storm carrier-directions and state: the Adaptive carriers `cars` of link l in the directions `dirs`
    // (0 = a->b, receiver b); false when none adapts
    bool ThStormSetup(ThRun& R, int l, const std::vector<int>& cars, const std::vector<int>& dirs, int64_t t0)
    {
        const Lk& L = T.lk[l];
        for (int k : cars)
        {
            if (!ThAdaptive(l, k))
            {
                continue; // 3.1: a Fixed carrier never shifts
            }
            for (int d : dirs)
            {
                R.cds.push_back(CdIndex(l, k, d));
            }
        }
        if (R.cds.empty())
        {
            return false;
        }
        const size_t n = R.cds.size();
        R.endAt.assign(n, t0);
        R.nextAt.assign(n, t0);
        R.esEnd.assign(n, -1);
        R.ovs.assign(n, 0);
        R.lastRise.assign(n, 0);
        R.cap.assign(n, 0);
        R.lastProf.assign(n, -1);
        R.sw.assign(n, 0);
        R.exc.assign(n, 0);
        R.esN.assign(n, 0);
        R.sec.assign(n, 0);
        for (size_t j = 0; j < n; ++j)
        {
            // config: the top-profile threshold of the storming receiver sits margin_db above the hop's calm MSE (never
            // raised: a hop already closer to its threshold keeps its own)
            R.shift.push_back(R.config ? std::min(0.0, L.mseNom + R.margin - L.mseReq[static_cast<size_t>(L.maxProfile)]) : 0.0);
            // first excursion after an exponential wait (the storm is already under way at t0)
            R.nextAt[j] = t0 + static_cast<int64_t>(std::llround(-std::log(1.0 - R.rng.U()) * (R.gapMean + R.gapMin)));
        }
        if (R.config && thAcm.size() != cd.size())
        {
            thAcm.assign(cd.size(), ThAcm());
        }
        return true;
    }

    void FootprintC4(Fault& f, ThRun& R)
    {
        const Lk& L = T.lk[f.link];
        if (!L.isRadio)
        {
            Die("fault '" + f.spec + "': P-29 needs a radio link");
        }
        // [DATA] switch-count threshold alarms of Network E and Insight PM; [INF] / [ASM] as tagged
        const double uRate = R.rng.U(), uOvs = R.rng.U();
        ThStormParams(R, &f, f.S("mech") == "config", uRate, uOvs);
        std::vector<int> dirs;
        const std::string dir = f.S("dir");
        if (dir == "ab" || dir == "both")
        {
            dirs.push_back(f.dirAB);
        }
        if (dir == "ba" || dir == "both")
        {
            dirs.push_back(1 - f.dirAB);
        }
        std::vector<int> cars;
        ForCars(f, [&](int k) { cars.push_back(k); });
        if (!ThStormSetup(R, f.link, cars, dirs, f.t0))
        {
            Die("fault '" + f.spec + "': P-29 needs an Adaptive carrier (links.csv acm_mode)");
        }
        f.rootLink.insert(f.link);
        f.affLink.insert(f.link);
        f.affNe.insert(L.a);
        f.affNe.insert(L.b);
    }

    void ApplyC4(Fault& f, int64_t t)
    {
        ThStormStep(thRun[f.idx], f.t0, t, true); // [fix] P-29 is alarm-silent
    }

    // C4 / C4b per second of an active storm (before StepRF): switch count of the previous second, then the MSE
    // overlay of this second.  The excursion peak is set from the calm MSE of the previous second (state of the
    // common RF loop, identical at both fidelities), so fades and noise keep their own effect.
    // [fix] silentFault: the storm of the alarm-silent fault P-29 (its overlay is no scripted frame stop for
    // TaRcfRaiseS); false for the C4b background storms
    void ThStormStep(ThRun& R, int64_t t0, int64_t t, bool silentFault = false)
    {
        for (size_t j = 0; j < R.cds.size(); ++j)
        {
            const int c = R.cds[j];
            const CD& x = cd[c];
            const Lk& L = T.lk[x.link];
            if (R.lastProf[j] >= 0 && x.prof != R.lastProf[j] && t > t0)
            {
                ++R.sw[j];
                auto& v = R.binSw[static_cast<int>((t - 1) / 900)];
                v.resize(R.cds.size(), 0);
                ++v[j];
            }
            R.lastProf[j] = x.prof;
            if (t >= R.endAt[j] && t >= R.nextAt[j])
            {
                // new excursion: 4 draws (dwell, overshoot, gap, ES)
                const double u1 = R.rng.U(), u2 = R.rng.U(), u3 = R.rng.U(), u4 = R.rng.U();
                const double q = 1.0 / R.dwell;
                int len = q >= 1 ? 1 : 1 + static_cast<int>(std::floor(std::log(1.0 - u1) / std::log(1.0 - q)));
                len = std::max(1, std::min(len, R.dwellMax));
                R.endAt[j] = t + len;
                R.ovs[j] = std::min(3.0 * R.ovsMean, -std::log(1.0 - u2) * R.ovsMean);
                R.nextAt[j] = R.endAt[j] + static_cast<int64_t>(std::ceil(R.gapMin)) +
                              static_cast<int64_t>(std::llround(-std::log(1.0 - u3) * R.gapMean));
                if (u4 < R.esP)
                {
                    R.esEnd[j] = t + std::max<int64_t>(1, std::llround(R.esLen));
                    ++R.esN[j];
                }
                ++R.exc[j];
            }
            const double sh = R.shift[j], hy = R.config ? R.hyst : C.acmHystDb;
            if (R.config)
            {
                thAcm[static_cast<size_t>(c)] = ThAcm{sh, hy, x.prof, t}; // misconfigured thresholds, this second
            }
            double rise = 0;
            if (t < R.endAt[j])
            {
                const double calm = x.lof ? L.mseNom : x.mse - R.lastRise[j];
                // profile the loop returns to after an excursion (up-shift needs mse < threshold - hysteresis)
                int pc = 0;
                for (int p = L.maxProfile; p >= 1; --p)
                {
                    if (calm < L.mseReq[p] + sh - hy)
                    {
                        pc = p;
                        break;
                    }
                }
                if (pc >= 1)
                {
                    // cap the peak below mseReq[1] (never profile 0, never SES / LOF); a link that calms
                    // at profile 1 may dip to 0 but stays below the SES threshold mseReq[0]
                    const double capv = std::min(C.mseLockDb - 1.0, (pc >= 2 ? L.mseReq[1] : L.mseReq[0]) - 0.5);
                    const double peak = std::min(capv, L.mseReq[pc] + sh + std::max(0.3, R.ovs[j]));
                    rise = std::max(0.0, peak - calm);
                    R.cap[j] = capv;
                }
                ++R.sec[j];
                ov.cdMseRise[c] += rise;
                if (silentFault)
                {
                    ov.cdMseRiseSil[c] += rise; // [fix]
                }
            }
            R.lastRise[j] = rise;
            if (t < R.esEnd[j])
            {
                ov.cdEsShare[c] = std::max(ov.cdEsShare[c], 1.0); // forced errored seconds at nominal level
                if (!silentFault)
                {
                    ov.cdEsShareNS[c] = std::max(ov.cdEsShareNS[c], 1.0); // [fix]
                }
            }
        }
    }

    // ------------------------------------------------------------------ C4b chronic ACM-storm background
    struct ThBgStorm
    {
        int link = -1;
        ThRun R;
        std::vector<std::pair<int64_t, int64_t>> eps; // storm episodes [start, end)
        size_t next = 0;
    };
    std::vector<ThBgStorm> thBg;
    bool thBgReady = false;

    // chronic storm links and their episodes, drawn once (hash per link on the appended stream RK_TH_ACM_BG; no
    // existing stream moves).  Episodes: alternating renewal, mean on run_s, mean off run_s x (1 - cover) / cover.
    void ThInitBg()
    {
        thBgReady = true;
        if (cfg.legacy || !cfg.background || !RealismOn("C4b"))
        {
            return;
        }
        const double share = C.Num("model.c4b.link_share", 0.012,
                                   "[DATA] share of links that are chronic ACM-storm links");
        if (share <= 0)
        {
            return;
        }
        const Quant qCover = C.Q("model.c4b.cover", Quant::From({{0, 0.03}, {0.5, 0.15}, {0.9, 0.45}, {1, 0.81}}),
                                 "[DATA] Network A chronic storm links: storm share of the week p50 0.15, max 0.81; p0 / p90 [INF]");
        const double runS = std::max(60.0, C.Num("model.c4b.run_s", 2400,
                                                 "[INF] Network A: mean length of a chronic run"));
        const double both = C.Num("model.c4b.dir_both_share", 0.36, "[DATA] Network E storm runs: the far end also storms in 36 %");
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            const Lk& L = T.lk[l];
            if (!L.isRadio)
            {
                continue;
            }
            const uint64_t ia = static_cast<uint64_t>(T.ne[L.a].id), ib = static_cast<uint64_t>(T.ne[L.b].id);
            Rng r(HashSeed(cfg.seed, RK_TH_ACM_BG, ia, ib));
            const double u0 = r.U(), uCov = r.U(), uDir = r.U(), uAB = r.U(), uOn = r.U(), uRate = r.U(), uOvs = r.U();
            if (u0 >= share)
            {
                continue;
            }
            ThBgStorm b;
            b.link = static_cast<int>(l);
            b.R.rng = Rng(HashSeed(cfg.seed, RK_TH_ACM_BG, ia * 1000003ULL + ib, 1));
            ThStormParams(b.R, nullptr, true, uRate, uOvs);
            const int dAB = uAB < 0.5 ? 0 : 1;
            std::vector<int> dirs{dAB};
            if (uDir < both)
            {
                dirs.push_back(1 - dAB);
            }
            const double cov = std::min(0.95, std::max(0.005, qCover.At(uCov)));
            const double offS = runS * (1.0 - cov) / cov;
            bool on = uOn < cov;
            double tt = 0;
            while (tt < static_cast<double>(simS))
            {
                const double d = std::max(60.0, -std::log(1.0 - b.R.rng.U()) * (on ? runS : offS));
                if (on)
                {
                    const int64_t s0 = std::llround(tt), s1 = std::min<int64_t>(simS, std::llround(tt + d));
                    if (s1 > s0)
                    {
                        b.eps.emplace_back(s0, s1);
                    }
                }
                tt += d;
                on = !on;
            }
            std::vector<int> cars;
            for (int k = 0; k < L.nCar; ++k)
            {
                cars.push_back(k);
            }
            // a chronic storm link stays chronic whatever the run length (a 15-min make_cases probe lists it as
            // standing even when no episode falls inside the probe)
            if (!ThStormSetup(b.R, b.link, cars, dirs, b.eps.empty() ? 0 : b.eps[0].first))
            {
                continue; // no Adaptive carrier (3.1)
            }
            const std::string dirS = dirs.size() == 2 ? "both" : dAB == 0 ? "ab" : "ba";
            int64_t stormS = 0;
            for (const auto& e : b.eps)
            {
                stormS += e.second - e.first;
            }
            auto entry = [&](const std::string& kind, int64_t a0, int64_t a1, const std::string& extra) {
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"" << kind << "\",\"target\":\"" << L.id << "\",\"t0\":" << a0 << ",\"t1\":" << a1
                   << ",\"params\":{\"dir\":\"" << dirS << "\",\"mech\":\"config\"" << extra << "},\"affected_ne_ids\":[" << T.ne[L.a].id
                   << "," << T.ne[L.b].id << "],\"affected_link_ids\":[\"" << L.id << "\"],\"root_ne_ids\":[],\"root_link_ids\":[\"" << L.id
                   << "\"]}";
                truthBg.push_back(os.str());
            };
            entry("chronic_acm_storm", 0, simS,
                  ",\"cover\":" + Fmt(cov, 3) + ",\"episodes\":" + std::to_string(b.eps.size()) + ",\"storm_s\":" + std::to_string(stormS));
            for (const auto& e : b.eps)
            {
                entry("acm_storm", e.first, e.second, "");
            }
            if (!b.eps.empty())
            {
                thBg.push_back(std::move(b));
            }
        }
    }

    // per second, after ApplyBackground (overlays reset): the active episode of each chronic storm link
    void ThBackground(int64_t t)
    {
        if (!thBgReady)
        {
            ThInitBg();
        }
        for (auto& b : thBg)
        {
            while (b.next < b.eps.size() && b.eps[b.next].second <= t)
            {
                ++b.next;
            }
            if (b.next < b.eps.size() && b.eps[b.next].first <= t)
            {
                ThStormStep(b.R, b.eps[b.next].first, t);
            }
        }
    }

    // C4 mech=config, called in StepRF right after the ACM loop (c.mse of this second known): the storming
    // receiver's decision re-run from the previous second's profile with the shifted thresholds and hysteresis.
    // A capacity factor applied after the ladder lookup (e.g. an XPIC penalty) is kept as a ratio.
    void ThAcmLoop(size_t i, int64_t t)
    {
        const ThAcm& a = thAcm[i];
        CD& c = cd[i];
        if (a.t != t || c.lof)
        {
            return;
        }
        const Lk& L = T.lk[c.link];
        const double k = L.ladder[static_cast<size_t>(c.prof)] > 0 ? c.br / L.ladder[static_cast<size_t>(c.prof)] : 1.0;
        int p = a.prev >= 0 ? std::min(a.prev, L.maxProfile) : c.prof;
        while (p > 0 && c.mse > L.mseReq[static_cast<size_t>(p)] + a.shift)
        {
            --p;
        }
        while (p < L.maxProfile && c.mse < L.mseReq[static_cast<size_t>(p) + 1] + a.shift - a.hyst)
        {
            ++p;
        }
        c.prof = p;
        c.br = L.ladder[static_cast<size_t>(p)] * k;
    }

    std::string TruthTH(const Fault& f) const
    {
        auto it = thRun.find(f.idx);
        if (it == thRun.end())
        {
            return "";
        }
        const ThRun& R = it->second;
        std::ostringstream o;
        if (f.id == "P-28")
        {
            size_t ci = 0;
            while (ci < R.circuits.size() && R.circuits[ci] != f.link)
            {
                ++ci;
            }
            const int fp = ci < R.circuits.size() ? (T.lk[f.link].a == f.fromNe ? R.portA[ci] : R.portB[ci]) : 1;
            o << ",\"label\":{\"category\":\"C3\",\"cause\":\"" << R.cause << "\",\"mode\":\"" << R.mode << "\",\"port_ne_id\":" << T.ne[f.fromNe].id
              << ",\"port\":\"E1-1." << fp << "\",\"service_ne_ids\":[";
            for (size_t i = 0; i < R.farNe.size(); ++i)
            {
                o << (i ? "," : "") << T.ne[R.farNe[i]].id;
            }
            o << "],\"rows\":" << R.rows << ",\"hits\":" << R.hits << ",\"hold_s\":" << R.holdS << ",\"lag_s\":[";
            for (size_t i = 0; i < R.lag.size(); ++i)
            {
                o << (i ? "," : "") << R.lag[i];
            }
            // circuit inventory (E1 port per end: the k-th circuit of an NE is its E1-1.k, catalog mask EN-N.N)
            o << "]},\"tdm_circuits\":[";
            for (size_t i = 0; i < R.circuits.size(); ++i)
            {
                const Lk& L = T.lk[R.circuits[i]];
                const bool fl = std::find(R.fLinks.begin(), R.fLinks.end(), R.circuits[i]) != R.fLinks.end();
                o << (i ? "," : "") << "{\"link_id\":\"" << JsonEsc(L.id) << "\",\"a\":" << T.ne[L.a].id << ",\"b\":" << T.ne[L.b].id
                  << ",\"port_a\":\"E1-1." << R.portA[i] << "\",\"port_b\":\"E1-1." << R.portB[i] << "\",\"faulted\":" << (fl ? "true" : "false")
                  << "}";
            }
            o << "]";
        }
        else
        {
            o << ",\"label\":{\"category\":\"C4\",\"cause\":\"" << (R.config ? "acm_config_low_margin" : "mse_bursts")
              << "\",\"mech\":\"" << (R.config ? "config" : "burst") << "\",\"dir\":\"" << JsonEsc(f.S("dir")) << "\",\"storms\":[";
            for (size_t j = 0; j < R.cds.size(); ++j)
            {
                const CD& x = cd[R.cds[j]];
                std::vector<int> per, bins; // bins with a switch (t / 900) and the switches of this carrier-direction there
                for (const auto& kv : R.binSw)
                {
                    bins.push_back(kv.first);
                    per.push_back(j < kv.second.size() ? kv.second[j] : 0);
                }
                o << (j ? "," : "") << "{\"rx_ne_id\":" << T.ne[x.rxNe].id << ",\"carrier\":" << x.car + 1 << ",\"switches\":" << R.sw[j]
                  << ",\"excursions\":" << R.exc[j] << ",\"excursion_s\":" << R.sec[j] << ",\"es_bursts\":" << R.esN[j]
                  << ",\"peak_cap_mse_db\":" << Fmt(R.cap[j], 2) << ",\"acm_shift_db\":" << Fmt(R.shift[j], 2) << ",\"bins\":[";
                for (size_t b = 0; b < bins.size(); ++b)
                {
                    o << (b ? "," : "") << bins[b];
                }
                o << "],\"switches_per_bin\":[";
                for (size_t b = 0; b < per.size(); ++b)
                {
                    o << (b ? "," : "") << per[b];
                }
                o << "]}";
            }
            o << "]}";
        }
        return o.str();
    }
    // ============================================================================================ [TH] end


    // ------------------------------------------------------------------ per-second fault effects
    bool Active(const Fault& f, int64_t t) const
    {
        if (f.id == "P-16" && f.S("drift") == "ramp")
        {
            return t >= f.t0; // ramps to extra_db at t1 then persists
        }
        return t >= f.t0 && t < f.t1;
    }

    template <typename Fn>
    void ForCars(const Fault& f, Fn fn)
    {
        for (int k = 0; k < T.lk[f.link].nCar; ++k)
        {
            if (f.car < 0 || f.car == k)
            {
                fn(k);
            }
        }
    }

    void LinkCut(int l)
    {
        for (int k = 0; k < T.lk[l].nCar; ++k)
        {
            ov.cdTxOff[CdIndex(l, k, 0)] = 1;
            ov.cdTxOff[CdIndex(l, k, 1)] = 1;
        }
        if (!T.lk[l].isRadio)
        {
            ov.lkWiredDown[l] = 1;
        }
    }

    void UnitDead(int l, int k, int dirFrom) // radio unit of the NE transmitting in dirFrom is dead
    {
        ov.cdTxOff[CdIndex(l, k, dirFrom)] = 1;
        ov.cdRxDead[CdIndex(l, k, 1 - dirFrom)] = 1;
    }

    void ApplyFault(Fault& f, int64_t t)
    {
        const std::string& id = f.id;
        if (id == "P-1")
        {
            double ramp = std::max(1.0, f.D("ramp_s"));
            double x = std::min(1.0, (t - f.t0 + 1) / ramp);
            if (f.t1Given)
            {
                x = std::min(x, std::max(0.0, (f.t1 - t) / ramp));
            }
            double att = f.D("depth_db") * x;
            ForCars(f, [&](int k) {
                ov.cdAtt[CdIndex(f.link, k, 0)] += att;
                ov.cdAtt[CdIndex(f.link, k, 1)] += att;
            });
        }
        else if (id == "P-2")
        {
            TeDark(f, f.ne, t, f.S("silent") == "false"); // [TE] 6.4: dark for the window (or dur_s), boot follows
        }
        else if (id == "P-3")
        {
            ov.extraDemand[f.ne] += TeR3Extra(f, t); // [TE] 6.9 (old: rate_mbps)
        }
        else if (id == "P-4")
        {
            double& c = ov.capLimit[f.link * 2 + f.dirAB];
            c = std::min(c, TeR4Cap(f, t)); // [TE] 6.9 (old: rate_mbps)
        }
        else if (id == "P-5")
        {
            ForCars(f, [&](int k) {
                double& s = ov.cdEsShare[CdIndex(f.link, k, f.dirAB)];
                s = std::max(s, f.D("es_share"));
            });
        }
        else if (id == "P-6")
        {
            double ex = f.D("backup_extra_db");
            const Lk& L = T.lk[f.link];
            bool onePlusOne = f.backupLink == f.link;
            if (onePlusOne)
            {
                ov.cdAtt[CdIndex(f.link, 1, 0)] += ex + cd[CdIndex(f.link, 1, 0)].atpcR; // [TC] 3.2 + ATPC range
                ov.cdAtt[CdIndex(f.link, 1, 1)] += ex + cd[CdIndex(f.link, 1, 1)].atpcR;
                if (t >= f.tSwitch)
                {
                    ov.cdTxOff[CdIndex(f.link, 0, 0)] = 1;
                    ov.cdTxOff[CdIndex(f.link, 0, 1)] = 1;
                }
                TeProtSwitch(f, L, t); // [TE] 6.8: each end 0..offset_max_s after tSwitch (old: both at tSwitch)
            }
            else
            {
                for (int k = 0; k < T.lk[f.backupLink].nCar; ++k)
                {
                    ov.cdAtt[CdIndex(f.backupLink, k, 0)] += ex + cd[CdIndex(f.backupLink, k, 0)].atpcR; // [TC] 3.2
                    ov.cdAtt[CdIndex(f.backupLink, k, 1)] += ex + cd[CdIndex(f.backupLink, k, 1)].atpcR;
                }
                if (t >= f.tSwitch)
                {
                    LinkCut(f.link);
                }
            }
        }
        else if (id == "P-7")
        {
            TeDark(f, f.ne, t, true); // [TE] 6.4 dur_s / 6.5 precursor=true (battery hold, under voltage first)
            for (int c : T.ne[f.ne].children)
            {
                TeDark(f, c, t, true);
            }
        }
        else if (id == "P-9")
        {
            ov.neLoss[f.ne] = std::max(ov.neLoss[f.ne], f.D("loss"));
        }
        else if (id == "P-10")
        {
            ov.neLoss[f.ne] = 1.0;
        }
        else if (id == "P-11")
        {
            ov.lkBlackhole[f.link] = 1;
        }
        else if (id == "P-12")
        {
            for (int k = 0; k < T.lk[f.link].nCar; ++k)
            {
                ov.cdAtt[CdIndex(f.link, k, 0)] += f.D("extra_db");
                ov.cdAtt[CdIndex(f.link, k, 1)] += f.D("extra_db");
            }
        }
        else if (id == "P-13")
        {
            ov.neSync[f.ne] = 1;
            if (t - f.t0 >= static_cast<int64_t>(f.D("holdover_s")))
            {
                // [ASM] holdover expired: transmit clock drifts, far ends see sporadic errors
                for (int l : T.ne[f.ne].links)
                {
                    int d = T.lk[l].a == f.ne ? 0 : 1;
                    for (int k = 0; k < T.lk[l].nCar; ++k)
                    {
                        double& s = ov.cdEsShare[CdIndex(l, k, d)];
                        s = std::max(s, 0.02);
                        double& sn = ov.cdEsShareNS[CdIndex(l, k, d)]; // [fix] P-13 is not silent
                        sn = std::max(sn, 0.02);
                    }
                }
            }
        }
        else if (id == "P-14")
        {
            std::string kind = f.S("kind");
            if (kind == "rain" || kind == "storm")
            {
                for (int l : f.affLink)
                {
                    double a = CellAtt(f, l, t);
                    if (a <= 0.01)
                    {
                        continue;
                    }
                    for (int k = 0; k < T.lk[l].nCar; ++k)
                    {
                        ov.cdAtt[CdIndex(l, k, 0)] += a;
                        ov.cdAtt[CdIndex(l, k, 1)] += a;
                    }
                }
                for (auto& o : f.neOutages)
                {
                    if (t >= o.second.first && t < o.second.second)
                    {
                        ov.neOff[o.first] = 1;
                        ov.neGasp[o.first] = 1;
                    }
                }
            }
            else if (kind == "temp")
            {
                for (int x : f.envNes)
                {
                    ov.neTemp[x] = 1;
                }
            }
            else if (kind == "mains")
            {
                for (int x : f.envNes)
                {
                    if (T.ne[x].hasGen)
                    {
                        ov.neUV[x] = 1;
                    }
                    else
                    {
                        TeDark(f, x, t, true); // [TE] 6.5 battery hold (under voltage), then dark
                    }
                }
            }
        }
        else if (id == "P-15")
        {
            std::string dir = f.S("dir"), mode = f.S("mode");
            double rise = f.D("mse_rise_db");
            std::vector<int> dirs;
            if (dir == "ab" || dir == "both")
            {
                dirs.push_back(f.dirAB);
            }
            if (dir == "ba" || dir == "both")
            {
                dirs.push_back(1 - f.dirAB);
            }
            ForCars(f, [&](int k) {
                for (int d : dirs)
                {
                    int c = CdIndex(f.link, k, d);
                    ov.cdMseRise[c] += rise;
                    if (mode == "crosspol" && T.lk[f.link].xpic)
                    {
                        ov.cdXpicLost[c] = 1;
                    }
                    if (mode == "self")
                    {
                        ov.cdEsShare[c] = std::max(ov.cdEsShare[c], 0.1); // [ASM] errors at nominal level
                        ov.cdEsShareNS[c] = std::max(ov.cdEsShareNS[c], 0.1); // [fix] P-15 is not silent
                    }
                }
            });
        }
        else if (id == "P-16")
        {
            double ex = f.D("extra_db");
            if (f.S("drift") == "ramp")
            {
                double span = static_cast<double>(std::max<int64_t>(1, f.t1 - f.t0));
                ex *= std::min(1.0, (t - f.t0 + 1) / span);
            }
            ForCars(f, [&](int k) {
                ov.cdAtt[CdIndex(f.link, k, 0)] += ex;
                ov.cdAtt[CdIndex(f.link, k, 1)] += ex;
            });
        }
        else if (id == "P-17")
        {
            std::string m = f.S("mode");
            int dFrom = f.dirAB; // unit at fromNe transmits in direction dirAB
            bool dead = m == "dead" || m == "one_carrier";
            if (m == "reboot")
            {
                int64_t cyc = static_cast<int64_t>(C.rebootOffS + C.rebootOnS);
                dead = ((t - f.t0) % std::max<int64_t>(1, cyc)) < static_cast<int64_t>(C.rebootOffS);
                TeRfuReset(f, t, std::max<int64_t>(1, cyc)); // [TE] 6.6: RFU reset at each restart
            }
            ForCars(f, [&](int k) {
                if (m == "pa_off")
                {
                    ov.cdTxOff[CdIndex(f.link, k, dFrom)] = 1;
                }
                else if (dead)
                {
                    UnitDead(f.link, k, dFrom);
                }
            });
        }
        else if (id == "P-18")
        {
            if (f.S("scope") == "ne")
            {
                ov.neMgmtOff[f.ne] = 1;
            }
            else
            {
                for (int x : f.groupNes)
                {
                    ov.neMgmtOff[x] = 1;
                }
            }
        }
        else if (id == "P-19")
        {
            if (f.tk == TK_NODE)
            {
                ov.nePort[f.ne] = 1;
            }
            else if (!T.lk[f.link].isRadio)
            {
                ov.lkWiredDown[f.link] = 1;
                ov.lkPortSide[f.link] |= 3;
            }
            else
            {
                ov.lkRouteDown[f.link] = 1;
                ov.lkPortSide[f.link] |= (T.lk[f.link].a == f.fromNe) ? 1 : 2;
            }
        }
        else if (id == "N-1")
        {
            LinkCut(f.link);
        }
        else if (id == "N-2")
        {
            for (int x : f.subtreeNes)
            {
                ov.neOverlayCut[x] = 1;
            }
        }
        else if (id == "N-4")
        {
            for (int x : f.groupNes)
            {
                TeDark(f, x, t, true); // [TE] 6.4 dur_s / 6.5 precursor=true
            }
        }
        else if (id == "N-5")
        {
            LinkCut(f.link);
            int ch = T.TreeChild(f.link) >= 0 ? T.TreeChild(f.link) : f.toNe;
            for (int x : f.subtreeNes)
            {
                int hops = T.ne[x].depth - T.ne[ch].depth + 1;
                if (t - f.t0 >= static_cast<int64_t>(C.syncDelayPerHop * hops))
                {
                    ov.neSync[x] = 1;
                }
            }
        }
        else if (id == "N-6")
        {
            int64_t per = std::max<int64_t>(60, static_cast<int64_t>(f.D("period_s")));
            int64_t ph = static_cast<int64_t>(f.D("phase_s"));
            if (((Epoch(t) - ph) % per + per) % per == 0)
            {
                for (int x : f.groupNes)
                {
                    if (f.rng.U() < f.D("share"))
                    {
                        PendAlarm p;
                        p.t = t + static_cast<int64_t>(f.rng.U() * f.D("jitter_s"));
                        p.ne = x;
                        p.key = AK_CONFIG_BACKUP;
                        p.keyStr = kAlarmKeys[AK_CONFIG_BACKUP];
                        p.dur = 0;
                        auto it = std::upper_bound(pendAlarms.begin(), pendAlarms.end(), p,
                                                   [](const PendAlarm& a, const PendAlarm& b) { return a.t < b.t; });
                        pendAlarms.insert(it, p);
                        f.participants.insert(x);
                        f.affNe.insert(x);
                    }
                }
            }
        }
        else if (id == "P-26" || id == "P-27")
        {
            TgApplyFault(f, t); // [TG] C1 / C2
        }
        else if (id == "P-29")
        {
            ApplyC4(f, t); // [TH]
        }
    }

    // ==========================================================================================================
    // [TD] Track TD (NMS timing and background alarms), realism v2 items 1.1, 5.1, 5.2, 5.5, 5.7
    // Every behaviour is gated by RealismOn("<step>") (false under
    // --legacy=1).  Every draw is hash-seeded on the TD stream range (RK_TD_* = 1400-1499), so no existing draw
    // moves.  Spontaneous and chronic events are background: never applied on a scenario's footprint (NEs and
    // links of an active fault) inside its fault window.
    // ==========================================================================================================
    enum TdKind
    {
        TDK_UNIT,  // 1703 short radio-unit fault: the unit is dead (state machines: far-end LOF, 1703 at the unit)
        TDK_PORT,  // 401 client-port flap: ov.nePort (state machine NA_PORT)
        TDK_SYNC,  // 5012 holdover: ov.neSync (NA_SYNC; Phase 1 5.6 companions follow)
        TDK_TEMP,  // 1756 extreme temperature: ov.neTemp
        TDK_UV,    // 32000 / 1762 under voltage: ov.neUV
        TDK_PROT,  // 1006 protection switchover EVENT on a 1+1 link end
        TDK_COMM,  // 5.2 chronic 1703: IDU-RFU communication only (no traffic loss: Network D 98 % of these rows without LOF)
        TDK_PORTC, // 5.2 chronic 401 on an idle port (no traffic loss)
        TDK_DIP,   // 5.2 chronic RF emitter: attenuation dip on one carrier-direction (RX level 1727 or LOF)
        TDK_MSE    // 5.2 chronic RF emitter: MSE rise on one carrier-direction (Radio signal degrade 604)
    };

    struct TdEv
    {
        int64_t t0 = 0, t1 = 0;
        int ne = -1, link = -1, car = 0, kind = 0, cdi = -1;
        double depth = 0;
        std::string key;
        bool chronic = false;
        int64_t u0 = -1, u1 = -1; // first / last applied second + 1 (truth)
    };

    struct TdChronic
    {
        int ne, link, car;
        std::string key;
        double rate;
    };

    bool tdOn11 = false, tdOn51 = false, tdOn52 = false, tdOn55 = false, tdOn57 = false;
    int tdPop = 0; // 0 net_a (default), 1 net_b, 2 net_d
    // 1.1
    Quant tdLcDetQ, tdLcJitQ;
    double tdLcDetMax = 900, tdLcPerHop = 73, tdLcSpreadMax = 361, tdLcCycle = 1191, tdLcEarly = 0.03;
    std::vector<int64_t> tdLcRaisedAt, tdLcClearAt;
    // detection anchor: a brief recovery (up to one poll period) does not restart the NMS detection of an outage
    std::vector<int64_t> tdUpAt, tdAnchor;
    std::vector<char> tdReachPrev;
    long tdLcAnchored = 0;
    long tdLcRaised = 0, tdLcCleared = 0, tdLcCancelled = 0, tdLcCapped = 0, tdLcEarlyN = 0;
    long tdLcFootKept = 0;            // [INT fix of TD 1.1] footprint raises kept at the base detection time
    std::vector<int64_t> tdLcBaseAt;  // [INT fix of TD 1.1] per NE: base (Phase 1) poll detection time, footprint NEs
    // 5.1 / 5.2
    std::vector<TdEv> tdEv;
    std::vector<size_t> tdAct;
    size_t tdNext = 0;
    std::vector<double> tdCdAtt, tdCdMse, tdCdRate; // per cd: chronic dip attenuation / MSE rise now, chronic dip rate
    std::vector<int> tdCdTouched;
    std::vector<TdChronic> tdChron;
    long tdSkipped = 0, tdCut = 0, tdOorTight = 0, tdChained = 0;
    // masking chain per state machine (carrier-direction or NE flag): an event that starts before the end of a masked
    // event's natural run + 30 s is dropped too, so the state machine of the case leaves the masked stretch in the
    // same state as in the no-fault twin (overlapping events merge into one raise there)
    std::map<int64_t, int64_t> tdMaskUntil;
    std::map<std::string, long> tdApplied;
    // 5.5
    double tdPLofBer = 0, tdPBerErr = 0, tdPEwLof = 0, tdPEwMse = 0, tdPIfDown = 0, tdPIfUp = 0, tdEwChronicPerDay = 1.58;
    Quant tdBerDurQ, tdLofBerLagQ;
    std::map<std::string, double> tdKeep;
    std::vector<char> tdLofPrev, tdMsePrev, tdPortPrev, tdForcedPrev;
    std::vector<int> tdPortLink, tdForcedEv;
    std::vector<int64_t> tdForcedLast;
    // memoryless triggers (no state that a scenario could shift, so a case adds no row its twin lacks)
    std::vector<double> tdBbePrev; // per cd: BBE per second of the current ES burst (a change = a new burst)
    double tdPEwChronicCap = 1.0;
    long tdBerLof = 0, tdBerErr = 0, tdEwN = 0, tdIfDownN = 0, tdIfUpN = 0, tdThinned = 0, tdBerForced = 0;
    // 5.7
    std::map<std::string, std::vector<double>> tdHourProf; // key -> 24 weights (hour, mean 1)
    std::map<std::string, std::vector<double>> tdHourCum;  // key -> cumulative mass at each run-hour boundary
    long tdWarped = 0;
    bool tdHourDone = false;
    std::map<std::string, std::set<std::string>> tdCatDev; // alarm catalog device_types per key (normalised)
    long tdDevCatalog = 0;

    static double TdU(uint64_t h)
    {
        return static_cast<double>(h >> 11) * (1.0 / 9007199254740992.0);
    }

    static std::string TdDev(const std::string& d) // "IP-20N" -> "IP20N"
    {
        std::string o;
        for (char ch : d)
        {
            if (ch != '-' && ch != ' ')
            {
                o += static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
            }
        }
        return o;
    }

    // device weight of a key at a link end: Phase 1 5.3 device factor when the calibration has the split; otherwise
    // 1 if the device raises the key in the real data (alarm catalog device_types), else 0 [INF]
    double TdDevW(const std::string& key, int ne, int l)
    {
        const std::string dev = EndDev(ne, l);
        double w = DevW(key, dev);
        if (w < 0 && key == "power_under_voltage")
        {
            w = DevW("power_under_voltage_1762", dev); // Network A writes 1762 (writer alias B1)
        }
        if (w >= 0)
        {
            return w;
        }
        auto it = tdCatDev.find(key);
        if (it == tdCatDev.end() || it->second.empty() || dev.empty())
        {
            return 1.0;
        }
        ++tdDevCatalog;
        return it->second.count(TdDev(dev)) ? 1.0 : 0.0;
    }

    // [fix] D5 exclusion sets = the scenario's SIGNATURE (no noise layer acts on a
    // scenario's target or signature path during its window, nothing more; D5Build has the table).
    //   n5: NEs whose NE-scope rows are the target or the signature (5.1 sync / temperature / under voltage / client
    //       port, 5.2 idle-port LoC, 5.5 NE companions, 6.5 under voltage; 6.4 power cycles);
    //   l5: links whose radio rows or PM (radio or Ethernet) are the signature (5.1 unit, 5.2 dip / MSE / RFU comm,
    //       1+1 switch, 5.5 radio companions, 2.3 flaps, 2.9 one-sided intervals; 6.4 cycles at either end);
    //   m5: management only (R-18): 6.4 power cycles and the TD 1.1 cut rule, nothing else;
    //   lcNe / lcLink: the fault's own management cut (TD 1.1).
    // Start rule (v2): an event is suppressed only when it would START inside the layer's D5 window [t0 - pre,
    // t1 + post) on a D5 element; an event that started earlier runs unchanged (into the window if it is long), and
    // nothing is ever cut, so the case equals its same-seed twin outside [t0 - pre, t1 + post] (plus the natural run
    // of a suppressed event).  Windows: TD 5.1 / 5.2 / 5.5 and TA 2.9 [t0 - 900, t1 + 300); TE 6.4 / 6.5
    // [t0 - 900, t1 + 900) (the INT margins); TG 2.3 [t0 - dead p100 - hold p100 - 60 s, t1 + 300) per flap.
    static constexpr int64_t kD5Pre = 900, kD5Post = 300;
    struct D5Set
    {
        std::set<int> n5, l5, m5, lcNe, lcLink;
        std::set<int> e5; // [fix] n5 + both ends of every l5 link: TD 5.x NE-scope kinds and 5.5 NE companions
        int64_t t0 = 0, t1 = 0; // fault window [t0, t1)
        // [fix] alarm-silent scenario (runner/expected_popups.json "silent": R-3, R-4, R-5, R-9, R-10,
        // R-11, N-2, C2, C4): start rule only.  No release rule (a background row cut at t0, or a TA 2.9 interval
        // resumed at t1 + 300, is an alarm row the twin does not have, and such a scenario must add none) and no TD 1.1
        // cap (it has no LOST CONTACT pop-up to protect)
        // [fix] final rule: an alarm-silent fault gets NO D5 handling at all (no start rule, no release rule,
        // no TA 2.9 window, no TG 2.3 window, no TE / TB / 5.5 exclusion, no TD 1.1 cap), so every background layer runs
        // exactly as in the twin and its alarm stream equals the twin's.  Any suppression there either added alarm rows
        // (cut, resume, split episodes: v4-v6 checks) or left a quiet patch on the path that marks where the fault is
        // (the only alarm-stream trace of a silent fault).  Its overlays are no scripted frame stop in the RCF
        // debounce (TaRcfRaiseS, v6), nor in the TD 5.5 companion skip, the TB 2.2 scintillation switch or the TB 2.8u
        // run stop (v8).  The [D5] log line still prints its sets.
        bool silent = false;
    };
    std::vector<D5Set> d5;

    void D5Build()
    {
        d5.assign(faults.size(), D5Set());
        if (faults.empty())
        {
            return;
        }
        // the no-fault routing (every hop in routing, every NE up): the service paths core <-> site whose Ethernet PM
        // carries the silent scenarios (MakeFlows: one core flow per site and direction over these paths)
        const int N = static_cast<int>(T.ne.size());
        // [fix] routed site paths with one hop out of routing (skip; -1: the no-fault routing)
        auto sitePaths = [&](int skip, std::vector<std::vector<int>>& sLk, std::vector<std::vector<int>>& sNe) {
            std::vector<std::vector<int>> pL(T.cores.size(), std::vector<int>(N, -1)), pN(T.cores.size(), std::vector<int>(N, -1));
            RouteFrom(T.cores, pL, pN, skip);
            sLk.assign(N, {});
            sNe.assign(N, {});
            for (int y = 0; y < N; ++y)
            {
                const Ne& n = T.ne[y];
                if (n.isCore || n.core < 0)
                {
                    continue;
                }
                int c = -1;
                for (size_t k = 0; k < T.cores.size(); ++k)
                {
                    if (T.cores[k] == n.core)
                    {
                        c = static_cast<int>(k);
                    }
                }
                if (c < 0 || pL[c][y] < 0)
                {
                    continue;
                }
                sNe[y].push_back(y);
                for (int x = y, g = 0; x != n.core && pL[c][x] >= 0 && g < N; ++g)
                {
                    sLk[y].push_back(pL[c][x]);
                    x = pN[c][x];
                    sNe[y].push_back(x);
                }
            }
        };
        // [fix] VPN paths (RouteFrom(vpnSrcs), as RouteVpns / VpnPath) with one hop out of routing (skip; -1:
        // none); the hop between two path NEs is the one MakeVpnFlows picks (lowest weight in routing), from either end
        auto vpnPaths = [&](int skip, std::vector<std::vector<int>>& vLk, std::vector<std::vector<int>>& vNe) {
            vLk.assign(vpns.size(), {});
            vNe.assign(vpns.size(), {});
            if (vpns.empty() || vpnSrcs.empty())
            {
                return;
            }
            std::vector<std::vector<int>> qL(vpnSrcs.size(), std::vector<int>(N, -1)), qN(vpnSrcs.size(), std::vector<int>(N, -1));
            RouteFrom(vpnSrcs, qL, qN, skip);
            for (size_t v = 0; v < vpns.size(); ++v)
            {
                const Vpn& V = vpns[v];
                const int slot = (V.src >= 0 && V.src < N) ? vpnSlot[V.src] : -1;
                if (slot < 0 || V.dst < 0 || V.dst >= N || qN[slot][V.dst] < 0)
                {
                    continue;
                }
                std::vector<int> p;
                for (int x = V.dst, g = 0; x != V.src && x >= 0 && g <= N; x = qN[slot][x], ++g)
                {
                    p.push_back(x);
                }
                if (p.empty() || p.size() > static_cast<size_t>(N))
                {
                    continue;
                }
                p.push_back(V.src);
                std::reverse(p.begin(), p.end());
                vNe[v] = p;
                for (size_t q = 0; q + 1 < p.size(); ++q)
                {
                    for (int dir = 0; dir < 2; ++dir)
                    {
                        const int from = dir == 0 ? p[q] : p[q + 1], to = dir == 0 ? p[q + 1] : p[q];
                        int l = -1;
                        for (int k : T.ne[from].links)
                        {
                            const int y = T.lk[k].a == from ? T.lk[k].b : T.lk[k].a;
                            if (y == to && k != skip && ls[k].routeUp && (l < 0 || T.lk[k].weight < T.lk[l].weight))
                            {
                                l = k;
                            }
                        }
                        if (l >= 0)
                        {
                            vLk[v].push_back(l);
                        }
                    }
                }
            }
        };
        std::vector<std::vector<int>> siteLk, siteNe; // routed path of site y: links, NEs (site ... core)
        sitePaths(-1, siteLk, siteNe);
        std::vector<std::vector<int>> vpnLk, vpnNe; // no-fault VPN paths: links, NEs (src ... dst)
        vpnPaths(-1, vpnLk, vpnNe);
        for (size_t i = 0; i < faults.size(); ++i)
        {
            const Fault& f = faults[i];
            D5Set& s = d5[i];
            const std::string& id = f.id;
            s.t0 = f.t0;
            s.t1 = (id == "P-16" && f.p.count("drift") && f.S("drift") == "ramp") ? simS : std::min(simS, f.t1);
            s.silent = id == "P-3" || id == "P-4" || id == "P-5" || id == "P-9" || id == "P-10" || id == "P-11" ||
                       id == "N-2" || id == "P-27" || id == "P-29"; // [fix]
            auto addNe = [&](int x) {
                if (x >= 0)
                {
                    s.n5.insert(x);
                }
            };
            auto addLk = [&](int l) {
                if (l >= 0)
                {
                    s.l5.insert(l);
                }
            };
            auto addNeLinks = [&](int x) {
                if (x >= 0)
                {
                    s.l5.insert(T.ne[x].links.begin(), T.ne[x].links.end());
                }
            };
            // full routed paths of the service flows of the sites in ys
            auto addPaths = [&](const std::vector<int>& ys) {
                for (int y : ys)
                {
                    if (y >= 0 && y < N)
                    {
                        s.l5.insert(siteLk[y].begin(), siteLk[y].end());
                    }
                }
            };
            // [fix] the VPN paths of the VPNs in vs
            auto addVpnPaths = [&](const std::vector<int>& vs) {
                for (int v : vs)
                {
                    s.l5.insert(vpnLk[v].begin(), vpnLk[v].end());
                }
            };
            // [fix] VPNs whose path holds NE n (source, transit or destination) or crosses link l
            auto throughV = [&](int n, int l) {
                std::vector<int> vs;
                for (size_t v = 0; v < vpnLk.size(); ++v)
                {
                    bool hit = false;
                    for (int x : vpnNe[v])
                    {
                        hit = hit || (n >= 0 && x == n);
                    }
                    for (int q : vpnLk[v])
                    {
                        hit = hit || (l >= 0 && q == l);
                    }
                    if (hit)
                    {
                        vs.push_back(static_cast<int>(v));
                    }
                }
                return vs;
            };
            // sites whose service flow passes NE n (its own flow included) or link l
            auto through = [&](int n, int l) {
                std::vector<int> ys;
                for (int y = 0; y < N; ++y)
                {
                    bool hit = false;
                    for (int x : siteNe[y])
                    {
                        hit = hit || (n >= 0 && x == n);
                    }
                    for (int q : siteLk[y])
                    {
                        hit = hit || (l >= 0 && q == l);
                    }
                    if (hit)
                    {
                        ys.push_back(y);
                    }
                }
                return ys;
            };
            // [fix] failover: the paths the flows crossing hop l take with l out of routing (core flows of the
            // sites, VPN flows; "traffic fails over when the mesh allows": SCENARIOS.md R-1 / N-1 / R-19)
            auto addFailover = [&](int l) {
                if (l < 0)
                {
                    return;
                }
                const std::vector<int> ys = through(-1, l), vs = throughV(-1, l);
                if (ys.empty() && vs.empty())
                {
                    return;
                }
                std::vector<std::vector<int>> aLk, aNe, avLk, avNe;
                sitePaths(l, aLk, aNe);
                vpnPaths(l, avLk, avNe);
                for (int y : ys)
                {
                    s.l5.insert(aLk[y].begin(), aLk[y].end());
                }
                for (int v : vs)
                {
                    s.l5.insert(avLk[v].begin(), avLk[v].end());
                }
            };
            std::vector<int> dead; // NEs the scenario powers down (target / signature, and their own management cut)
            if (id == "P-1" || id == "N-1" || id == "P-26")
            {
                // R-1 / N-1: radio set at both ends of the hop (+ LOST CONTACT below: management, TD 1.1 cut rule);
                // C1: the hop leaves routing, radio clean, LOST CONTACT below
                addLk(f.link);
                s.lcLink.insert(f.link);
                if (id != "P-26")
                {
                    // [fix] R-1 / N-1: the routed paths (core and VPN) of the flows crossing the hop (on a bridge
                    // hop they drop to zero along their whole path) and their failover paths
                    addPaths(through(-1, f.link));
                    addVpnPaths(throughV(-1, f.link));
                    addFailover(f.link); // [fix] R-1 / N-1: the failover paths of the flows crossing the hop
                }
            }
            else if (id == "P-2")
            {
                dead.push_back(f.ne); // R-2: the dark NE; its neighbours' radio set on its hops
            }
            else if (id == "P-3")
            {
                // R-3: throughput / utilisation along the core-to-site path of the target site: the routed path of its
                // core flow (the extra demand rides it) and its management-tree path (truth footprint)
                addNe(f.ne);
                addPaths({f.ne});
                for (int x = f.ne, g = 0; x >= 0 && T.ne[x].treeLink >= 0 && g < N; ++g)
                {
                    addLk(T.ne[x].treeLink);
                    x = T.ne[x].father;
                }
            }
            else if (id == "P-4" || id == "P-5" || id == "P-12" || id == "P-15" || id == "P-16" || id == "P-29")
            {
                addLk(f.link); // R-4 the capped hop, R-5 / R-12 / R-15 / R-16 / C4 the hop
                if (id == "P-4")
                {
                    // [fix] R-4: a->b throughput collapses downstream: the routed paths (core and VPN) of the flows
                    // crossing the capped hop
                    addPaths(through(-1, f.link));
                    addVpnPaths(throughV(-1, f.link));
                }
            }
            else if (id == "P-6")
            {
                addLk(f.link); // R-6: primary and backup
                addLk(f.backupLink);
                s.lcLink.insert(f.link);
                if (f.backupLink >= 0)
                {
                    s.lcLink.insert(f.backupLink);
                }
            }
            else if (id == "P-7")
            {
                dead.push_back(f.ne); // R-7: mast and its direct children dark
                dead.insert(dead.end(), T.ne[f.ne].children.begin(), T.ne[f.ne].children.end());
            }
            else if (id == "P-9" || id == "P-10")
            {
                // R-9 / R-10: the node's links and the full routed paths of every service flow through or to the node
                addNe(f.ne);
                addNeLinks(f.ne);
                addPaths(through(f.ne, -1));
                addVpnPaths(throughV(f.ne, -1)); // [fix] MakeVpnFlows: surv *= 1 - neLoss on every VPN path NE
            }
            else if (id == "P-11")
            {
                // R-11: the hop (still loaded) and the paths of the flows it black-holes (zero beyond the hop, either
                // direction)
                addLk(f.link);
                addPaths(through(-1, f.link));
                addVpnPaths(throughV(-1, f.link)); // [fix] MakeVpnFlows: surv = 0 on ov.lkBlackhole
            }
            else if (id == "P-13")
            {
                addNe(f.ne); // R-13: holdover at the NE, forced ES at the far ends of its hops
                addNeLinks(f.ne);
            }
            else if (id == "P-14")
            {
                if (f.p.count("kind") && f.S("kind") == "mains")
                {
                    for (int x : f.envNes)
                    {
                        if (!T.ne[x].hasGen)
                        {
                            dead.push_back(x);
                        }
                    }
                }
                for (const auto& o : f.neOutages)
                {
                    dead.push_back(o.first); // storm mains dips
                }
                s.l5.insert(f.affLink.begin(), f.affLink.end()); // the rain track: every hop at >= 3 dB
                s.n5.insert(f.envNes.begin(), f.envNes.end());   // temp / mains / storm radius
            }
            else if (id == "P-17")
            {
                addLk(f.link); // R-17: the hop; the unit's NE a (root NE: RFU comm failure at a)
                addNe(f.fromNe);
                s.lcLink.insert(f.link);
            }
            else if (id == "P-18")
            {
                // R-18: management only (LOST CONTACT at the NE or the subnet; PM and traffic unchanged)
                s.m5.insert(f.rootNe.begin(), f.rootNe.end());
                s.lcNe.insert(f.rootNe.begin(), f.rootNe.end());
            }
            else if (id == "P-19")
            {
                if (f.link < 0)
                {
                    addNe(f.ne); // node: Loss of Carrier at the site, the site's own flows drop to 0
                    addPaths({f.ne});
                    s.lcNe.insert(f.ne);
                }
                else
                {
                    addLk(f.link); // link: Loss of Carrier at both ends, routing fails over, management below lost
                    addNe(f.fromNe);
                    addNe(f.toNe);
                    s.lcLink.insert(f.link);
                    addPaths(through(-1, f.link)); // [fix] the routed paths (core, VPN) of the flows crossing it
                    addVpnPaths(throughV(-1, f.link));
                    addFailover(f.link); // [fix] the failover paths of the flows crossing the link
                }
            }
            else if (id == "N-2")
            {
                // N-2: the pinned overlay: the edge and the routed paths of every subtree site's flows (dropped)
                addLk(f.link);
                addPaths(f.subtreeNes);
            }
            else if (id == "N-4")
            {
                dead.insert(dead.end(), f.groupNes.begin(), f.groupNes.end());
            }
            else if (id == "N-5")
            {
                addLk(f.link); // the N-1 set on the hop + the holdover cascade on the subtree
                s.n5.insert(f.subtreeNes.begin(), f.subtreeNes.end());
                s.lcLink.insert(f.link);
            }
            else if (id == "P-27")
            {
                // C2: the PE is the target; its VPN paths carry only an Ethernet (VPN throughput) change and the design
                // requires radio PM identical to the twin, so radio-layer background stays on them
                addNe(f.ne);
            }
            else if (id == "P-28")
            {
                // C3: the attachment-circuit end a and the service ends (TDM keys only; radio untouched)
                s.n5.insert(f.rootNe.begin(), f.rootNe.end());
                s.n5.insert(f.affNe.begin(), f.affNe.end());
            }
            // N-6: no root cause and no D5 element (no noise layer writes the configuration-backup keys)
            for (int x : dead)
            {
                if (x < 0)
                {
                    continue;
                }
                s.n5.insert(x);
                s.lcNe.insert(x);
                addNeLinks(x);
            }
            s.e5 = s.n5; // [fix] TD 5.x NE scope: the target NEs and both ends of every signature hop
            for (int l : s.l5)
            {
                s.e5.insert(T.lk[l].a);
                s.e5.insert(T.lk[l].b);
            }
        }
        // the sets, for the twin accounting (stderr: the run's sim.log, not the output folder)
        for (size_t i = 0; i < faults.size(); ++i)
        {
            const D5Set& s = d5[i];
            std::ostringstream os;
            os << "[D5] " << faults[i].id << " t0=" << s.t0 << " t1=" << s.t1;
            auto nes = [&](const char* k, const std::set<int>& v) {
                os << " " << k << "=";
                bool first = true;
                for (int x : v)
                {
                    os << (first ? "" : ",") << T.ne[x].id;
                    first = false;
                }
            };
            nes("n5", s.n5);
            nes("m5", s.m5);
            nes("lcNe", s.lcNe);
            nes("e5", s.e5);
            os << " l5=";
            bool first = true;
            for (int l : s.l5)
            {
                os << (first ? "" : ",") << T.lk[l].id;
                first = false;
            }
            std::cerr << os.str() << "\n";
        }
    }

    // [fix] start rule: an event of an NE-scope layer starting at t on NE ne is suppressed when t lies in
    // [t0 - pre, t1 + post) of a fault whose n5 holds ne
    // [fix] none of the D5 helpers acts for an alarm-silent fault (D5Set.silent)
    bool D5NeStart(int ne, int64_t t, int64_t pre, int64_t post) const
    {
        for (const auto& s : d5)
        {
            if (!s.silent && t >= s.t0 - pre && t < s.t1 + post && s.n5.count(ne))
            {
                return true;
            }
        }
        return false;
    }

    // [fix] as D5NeStart on e5 (n5 + ends of l5): TD 5.x NE-scope kinds and the 5.5 NE companions
    bool D5NeStartTd(int ne, int64_t t, int64_t pre, int64_t post) const
    {
        for (const auto& s : d5)
        {
            if (!s.silent && t >= s.t0 - pre && t < s.t1 + post && s.e5.count(ne))
            {
                return true;
            }
        }
        return false;
    }

    // [fix] release rule: the earliest fault start t0 in (a, b) of a D5 set holding the element (NE scope: e5
    // when td, else n5; link scope: l5); -1: none.  An event running from a to b ends there.
    int64_t D5CutAt(bool neScope, bool td, int ne, int l, int64_t a, int64_t b) const
    {
        int64_t c = -1;
        for (const auto& s : d5)
        {
            if (s.silent)
            {
                continue; // [fix] no release rule for an alarm-silent scenario
            }
            const bool on = neScope ? (td ? s.e5.count(ne) > 0 : s.n5.count(ne) > 0) : (l >= 0 && s.l5.count(l) > 0);
            if (on && s.t0 > a && s.t0 < b && (c < 0 || s.t0 < c))
            {
                c = s.t0;
            }
        }
        return c;
    }

    // [fix] TA 2.9: the on-interval [a, b) of link l without the D5 windows of l: a part that would start in
    // [t0 - 900, t1 + 300) is dropped (start rule), a part running at t0 ends at t0 (release rule); the interval
    // resumes at t1 + 300 as in the twin (a one-sided path condition, not an alarm episode)
    // [fix] alarm-silent scenario (D5Set.silent): no TA 2.9 window at all, the interval runs exactly as in the
    // twin (v7: as every background layer of a silent fault).  A drop, cut or resume added alarm rows (v4) or radio PM
    // that differed from the twin for hours after the window (v5).  make_cases keeps targets off the 2.9 links its
    // 15-min probe sees, not off every class link, so a P-5 / P-29 target can carry a 2.9 interval.
    void TaD5Split(int l, int64_t a, int64_t b, std::vector<std::pair<int64_t, int64_t>>& out) const
    {
        std::vector<std::pair<int64_t, int64_t>> w; // [t0 - 900, t1 + 300) of the non-silent faults on l
        for (const auto& s : d5)
        {
            if (l >= 0 && s.l5.count(l) && !s.silent)
            {
                w.emplace_back(s.t0 - kD5Pre, s.t1 + kD5Post);
            }
        }
        std::sort(w.begin(), w.end());
        for (const auto& x : w)
        {
            const int64_t lo = x.first, hi = x.second;
            if (a >= b)
            {
                break;
            }
            if (a >= hi)
            {
                continue;
            }
            if (a >= lo)
            {
                a = hi; // starts inside the window: dropped, resumes after it
                continue;
            }
            const int64_t t0 = lo + kD5Pre;
            if (b > t0)
            {
                out.emplace_back(a, t0); // running at t0: ends at t0
                a = hi;
            }
        }
        if (b > a)
        {
            out.emplace_back(a, b);
        }
    }

    // [fix] start rule for a link-scope layer: link l in l5 and the start t in [t0 - pre, t1 + post)
    bool D5LinkStart(int l, int64_t t, int64_t pre, int64_t post) const
    {
        if (l < 0)
        {
            return false;
        }
        for (const auto& s : d5)
        {
            if (!s.silent && t >= s.t0 - pre && t < s.t1 + post && s.l5.count(l))
            {
                return true;
            }
        }
        return false;
    }

    // [fix] TD 1.1: end of an active fault window when NE ne is in the fault's footprint AND the outage root x is
    // the fault's own cut (a NE the scenario takes down, or x's tree hop is the scenario's cut hop) (-1: none).  A
    // background outage (2.3 flap train, 5.1 unit fault, 6.4 power cycle) keeps the twin's drawn delay and timing.
    // [fix] x's tree hop on the signature (l5) counts as the fault's cut too: a physical fade or field
    // that drops a signature hop briefly (P-14 rain, P-12, P-15, P-16) has no lcLink, and its LOST CONTACT
    // pop-up must survive an outage shorter than the drawn delay (the release kept it).  The D5 layers that drop hops
    // (2.3 flaps, 5.x unit faults, 6.4 cycles) are suppressed on l5 inside the window.  n5 alone is not enough (the
    // C2 PE: background rows of its subtree stay as in the twin).
    // [fix] never for an alarm-silent scenario: it cuts no management, so every outage in its window is
    // background and keeps the twin's timing
    int64_t TdLcWindowEnd(int ne, int x, int64_t t) const
    {
        int64_t e = -1;
        for (size_t i = 0; i < faults.size() && i < d5.size(); ++i)
        {
            const Fault& f = faults[i];
            const D5Set& s = d5[i];
            if (s.silent || !Active(f, t) || !(f.ne == ne || f.affNe.count(ne) || f.rootNe.count(ne)))
            {
                continue;
            }
            const int tl = T.ne[x].treeLink;
            if (!(s.lcNe.count(x) || (tl >= 0 && (s.lcLink.count(tl) || s.l5.count(tl)))))
            {
                continue;
            }
            e = e < 0 ? s.t1 : std::min(e, s.t1);
        }
        return e;
    }

    // [fix] TD 5.1 / 5.2 event on a D5 element that would start at t inside [t0 - 900, t1 + 300) (start rule)
    // [fix] NE-scope kinds on e5 (the target NEs and both ends of every signature hop)
    static bool TdNeScope(const TdEv& e)
    {
        return e.kind == TDK_PORT || e.kind == TDK_SYNC || e.kind == TDK_TEMP || e.kind == TDK_UV || e.kind == TDK_PORTC;
    }
    bool TdD5Ev(const TdEv& e, int64_t t) const
    {
        return TdNeScope(e) ? D5NeStartTd(e.ne, t, kD5Pre, kD5Post) : D5LinkStart(e.link, t, kD5Pre, kD5Post);
    }
    // [fix] release rule: an event already running at t inside [t0, t1 + 300) of a D5 set holding its element
    // [fix] not for an alarm-silent scenario (D5Set.silent: start rule only)
    bool TdD5Run(const TdEv& e, int64_t t) const
    {
        const bool neScope = TdNeScope(e);
        for (const auto& s : d5)
        {
            if (s.silent || t < s.t0 || t >= s.t1 + kD5Post)
            {
                continue;
            }
            if (neScope ? s.e5.count(e.ne) > 0 : (e.link >= 0 && s.l5.count(e.link) > 0))
            {
                return true;
            }
        }
        return false;
    }

    // ---------------------------------------------------------------------------------------------- init
    void TdInit()
    {
        tdOn11 = RealismOn("1.1");
        tdOn51 = RealismOn("5.1") && cfg.background;
        tdOn52 = RealismOn("5.2") && cfg.background;
        tdOn55 = RealismOn("5.5") && cfg.background;
        tdOn57 = RealismOn("5.7") && cfg.background;
        std::string pop;
        for (char ch : C.population)
        {
            pop += static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
        }
        tdPop = pop.find("net_b") != std::string::npos ? 1 : (pop.find("net_d") != std::string::npos ? 2 : 0);
        if (!cfg.alarmCatalog.empty() && (tdOn51 || tdOn52))
        {
            std::ifstream tf(cfg.alarmCatalog);
            if (tf)
            {
                JVal cat = LoadJsonFile(cfg.alarmCatalog);
                const JVal* ty = cat.Get("types");
                for (const char* k : {"rfu_comm_failure", "eth_loss_of_carrier", "sync_holdover", "temperature_extreme",
                                      "power_under_voltage", "power_under_voltage_1762", "protection_switch", "rsl_out_of_range",
                                      "radio_lof", "radio_signal_degrade"})
                {
                    const JVal* e = ty ? ty->Get(k) : nullptr;
                    const JVal* dt = e ? e->Get("device_types") : nullptr;
                    if (dt && dt->t == JVal::OBJ)
                    {
                        for (const auto& kv : dt->o)
                        {
                            tdCatDev[k].insert(TdDev(kv.first));
                        }
                    }
                }
                if (tdCatDev.count("power_under_voltage_1762") && tdPop == 0)
                {
                    tdCatDev["power_under_voltage"] = tdCatDev["power_under_voltage_1762"]; // Network A style writes 1762
                }
            }
        }
        tdCdAtt.assign(cd.size(), 0);
        tdCdMse.assign(cd.size(), 0);
        tdCdRate.assign(cd.size(), 0);
        TdInitLc();
        TdInitHour();
        TdInitSpont();
        TdInitChronicRf();
        TdInit55();
        std::sort(tdEv.begin(), tdEv.end(), [](const TdEv& a, const TdEv& b) { return a.t0 < b.t0; });
    }

    // ---------------------------------------------------------------------------------------------- 1.1
    // LOST CONTACT: fast detection, slow clear.  Detection: the delay after the outage of the highest unreachable
    // ancestor (root) is drawn ONCE per root outage from propagation.rf_lof_to_lc_by_hop.0.delay_s (Network A LOF ->
    // LOST CONTACT at hop 0: p10 29, p50 232, p90 677 s), plus the per-hop polling delay (h x poll_delay_s_per_hop
    // slope) capped at propagation.lc_burst.onset_spread_s p90: the N-1 cascade keeps its hop order.  An outage
    // shorter than its detection delay raises nothing.  Scenario NEs: the raise stays inside the fault window.
    // Clear: NMS clear cycle anchored at the raise (Network A durations 1,191 s on 71-86 % of rows, 2 x and 3 x
    // the cycle above): the first sweep raise + k x cycle (+ jitter) at which the NE is reachable; a share of
    // instances clears at the next fast poll (early_share).
    void TdInitLc()
    {
        if (!tdOn11)
        {
            return;
        }
        tdLcDetQ = C.Q("propagation.rf_lof_to_lc_by_hop.0.delay_s", Quant::From({{0.10, 29}, {0.50, 232}, {0.90, 677}}),
                       "[DATA] 1.1 Network A LOF -> LOST CONTACT delay at hop 0");
        tdLcDetMax = C.Num("propagation.lc_detect.max_s", 900, "[INF] 1.1 real fit cuts delays over 900 s");
        tdLcPerHop = C.pollDelayPerHop;
        if (!(tdLcPerHop > 0))
        {
            const JVal* sp = C.Find("propagation.lc_burst.onset_spread_s.p50");
            const JVal* sz = C.Find("propagation.lc_burst.size_ne.p50");
            tdLcPerHop = (sp && sp->IsNum() && sz && sz->IsNum() && sz->Num() > 1) ? sp->Num() / (sz->Num() - 1) : 73.0;
        }
        tdLcSpreadMax = C.Num("propagation.lc_burst.onset_spread_s.p90", 361, "[DATA] 1.1 Network A LOST CONTACT burst onset spread p90");
        double mo = 0;
        if (const JVal* v = C.Find("propagation.mgmt_outage_min.p50"); v && v->IsNum())
        {
            mo = v->Num() * 60.0;
        }
        tdLcCycle = C.Num("propagation.lc_clear.cycle_s", mo > 0 ? mo : 1191,
                          mo > 0 ? "[INF] 1.1 NMS clear cycle = 60 x propagation.mgmt_outage_min p50"
                                 : "[DATA] 1.1 Network A LOST CONTACT duration p50");
        const double earlyDef[3] = {0.027, 0.19, 0.25};
        tdLcEarly = C.Num("propagation.lc_clear.early_share", earlyDef[tdPop],
                          "[DATA] 1.1 share of LOST CONTACT rows shorter than one cycle (Network A 0.027, Network B 0.19, Network D 0.25)");
        tdLcJitQ = C.Q("propagation.lc_clear.jitter_s", Quant::From({{0.05, -3}, {0.25, -1}, {0.50, 0}, {0.75, 6}, {0.95, 12}}),
                       "[DATA] 1.1 Network A LOST CONTACT p5-p75 around the cycle (1,188-1,197 s)");
        tdLcRaisedAt.assign(ns.size(), -1);
        tdLcBaseAt.assign(ns.size(), -1);
        tdLcClearAt.assign(ns.size(), -1);
        tdUpAt.assign(ns.size(), -1);
        tdAnchor.assign(ns.size(), -1);
        tdReachPrev.assign(ns.size(), 1);
    }

    // replaces the poll block of StepReach for NE n (the reach bookkeeping above it is unchanged)
    void TdLc(int n, int64_t t)
    {
        NeSt& s = ns[n];
        const int P = std::max(1, static_cast<int>(C.pollPeriod));
        if (s.reach && !tdReachPrev[n])
        {
            tdUpAt[n] = t;
        }
        tdReachPrev[n] = s.reach ? 1 : 0;
        if (!s.reach && !s.lcOpen && s.lcPendingAt < 0)
        {
            int h = 0, x = n;
            while (T.ne[x].father >= 0 && !ns[T.ne[x].father].fwd)
            {
                x = T.ne[x].father;
                ++h;
            }
            int64_t r0 = ns[x].unreachSince >= 0 ? ns[x].unreachSince : (s.unreachSince >= 0 ? s.unreachSince : t);
            // a flap: the root was back for at most one poll period, so the NMS never saw it recover [INF]
            if (tdAnchor[x] >= 0 && tdUpAt[x] >= 0 && r0 >= tdUpAt[x] && r0 - tdUpAt[x] <= P && tdAnchor[x] <= r0)
            {
                r0 = tdAnchor[x];
                ++tdLcAnchored;
            }
            tdAnchor[x] = r0;
            Rng r(HashSeed(cfg.seed, RK_TD_LCDET, static_cast<uint64_t>(T.ne[x].id), static_cast<uint64_t>(r0)));
            const double d = std::min(tdLcDetMax, std::max(1.0, tdLcDetQ.At(r.U())));
            const double sp = std::min(h * tdLcPerHop, tdLcSpreadMax);
            int64_t at = r0 + static_cast<int64_t>(std::llround(d + sp));
            const int64_t we = TdLcWindowEnd(n, x, t); // [fix] only when the outage root is the fault's own cut
            if (we >= 0 && at > we - 30)
            {
                at = std::max<int64_t>(t, we - 30); // the LOST CONTACT pop-up stays inside the fault window
                ++tdLcCapped;
            }
            s.lcPendingAt = std::max<int64_t>(t, at);
            // [INT fix of TD 1.1] a scenario footprint NE remembers when the base poll block would
            // have raised (first poll at or after its own outage start + per-hop delay), so that an outage that ends
            // before the drawn detection delay still gives its LOST CONTACT pop-up (as before 1.1)
            tdLcBaseAt[n] = -1;
            if (we >= 0)
            {
                const int64_t u0 = s.unreachSince >= 0 ? s.unreachSince : t;
                const int64_t ph = s.pollPhase;
                const int64_t kp = u0 <= ph ? 0 : (u0 - ph + P - 1) / P;
                tdLcBaseAt[n] = ph + kp * P + static_cast<int64_t>(std::llround(h * C.pollDelayPerHop));
            }
        }
        if (s.lcPendingAt >= 0 && t >= s.lcPendingAt && !s.reach) // [INT] reachable: the cancel branch below
        {
            if (!s.lcOpen)
            {
                s.lcEv = Raise(n, -1, 0, AK_LOST_CONTACT, t);
                s.lcOpen = true;
                tdLcRaisedAt[n] = t;
                tdLcClearAt[n] = -1;
                ++tdLcRaised;
            }
            s.lcPendingAt = -1;
        }
        if (s.reach && s.lcPendingAt >= 0)
        {
            const int64_t tb = tdLcBaseAt[n];
            if (tb >= 0 && tb < t && !s.lcOpen)
            {
                // [INT fix of TD 1.1] footprint NE back before the drawn delay: keep the raise the base poll block
                // made while the NE was still unreachable (raised at tb < t; events are sorted by raise time)
                s.lcEv = Raise(n, -1, 0, AK_LOST_CONTACT, tb);
                s.lcOpen = true;
                tdLcRaisedAt[n] = tb;
                tdLcClearAt[n] = -1;
                ++tdLcRaised;
                ++tdLcFootKept;
            }
            else
            {
                ++tdLcCancelled; // back before the NMS noticed: no LOST CONTACT
            }
            s.lcPendingAt = -1;
            tdLcBaseAt[n] = -1;
        }
        if (!s.lcOpen)
        {
            return;
        }
        if (!s.reach)
        {
            tdLcClearAt[n] = -1; // the next sweep finds it unreachable
            return;
        }
        if (tdLcClearAt[n] < 0)
        {
            const int64_t tr = tdLcRaisedAt[n] >= 0 ? tdLcRaisedAt[n] : t;
            const uint64_t id = static_cast<uint64_t>(T.ne[n].id);
            Rng r(HashSeed(cfg.seed, RK_TD_LCCLR, id, static_cast<uint64_t>(tr)));
            if (r.U() < tdLcEarly)
            {
                const int64_t ph = s.pollPhase;
                const int64_t k = t <= ph ? 0 : (t - ph + P - 1) / P;
                tdLcClearAt[n] = ph + k * P; // the next fast poll
                ++tdLcEarlyN;
            }
            else
            {
                const double cy = std::max(60.0, tdLcCycle);
                int64_t k = std::max<int64_t>(1, static_cast<int64_t>(std::floor(static_cast<double>(t - tr) / cy)));
                int64_t at = -1;
                for (int guard = 0; guard < 100000; ++guard, ++k)
                {
                    Rng rj(HashSeed(cfg.seed, RK_TD_LCCLR, id, static_cast<uint64_t>(tr), static_cast<uint64_t>(k)));
                    at = tr + static_cast<int64_t>(std::llround(k * cy + tdLcJitQ.At(rj.U())));
                    if (at >= t)
                    {
                        break;
                    }
                }
                tdLcClearAt[n] = std::max(at, t);
            }
        }
        if (t >= tdLcClearAt[n])
        {
            Clear(s.lcEv, t);
            s.lcOpen = false;
            s.lcEv = -1;
            tdLcClearAt[n] = -1;
            ++tdLcCleared;
        }
    }

    // ---------------------------------------------------------------------------------------------- 5.7
    // hour-of-day profiles of background keys (alarms.hour_profile_by_key.<key> = 24 weights, mean 1, fitted
    // on the alarms of several weeks).  A background raise time drawn uniformly over the run is mapped through the inverse
    // CDF of the profile over the run: the count (rate) is kept, the daily shape follows the data.  No profile in
    // the calibration = flat (old behaviour).
    void TdInitHour()
    {
        if (tdHourDone)
        {
            return;
        }
        tdHourDone = true;
        tdOn57 = RealismOn("5.7") && cfg.background;
        if (!tdOn57)
        {
            return;
        }
        const JVal* hp = C.Find("alarms.hour_profile_by_key");
        if (!hp || hp->t != JVal::OBJ)
        {
            C.Rec("alarms.hour_profile_by_key", "fallback", "[ASM] 5.7 no profile: flat hour of day", "{}");
            return;
        }
        for (const auto& kv : hp->o)
        {
            const JVal* a = kv.second.t == JVal::ARR ? &kv.second : kv.second.Get("by_hour_utc");
            if (!a || a->t != JVal::ARR || a->a.size() != 24)
            {
                continue;
            }
            std::vector<double> w(24, 1.0);
            double m = 0;
            for (int h = 0; h < 24; ++h)
            {
                w[h] = std::max(0.02, a->a[h].Num(1.0));
                m += w[h] / 24.0;
            }
            for (double& x : w)
            {
                x /= std::max(1e-9, m);
            }
            tdHourProf[kv.first] = w;
            // cumulative mass over the run at each hour boundary of the epoch clock
            std::vector<double> cum(1, 0.0);
            for (int64_t s = 0; s < simS;)
            {
                const int64_t e = Epoch(s);
                const int hr = static_cast<int>((((e % 86400) + 86400) % 86400) / 3600);
                const int64_t nxt = std::min<int64_t>(simS, s + (3600 - (((e % 3600) + 3600) % 3600)));
                cum.push_back(cum.back() + w[hr] * static_cast<double>(nxt - s));
                s = nxt;
            }
            tdHourCum[kv.first] = cum;
        }
        C.Rec("alarms.hour_profile_by_key", "calib", "5.7", std::to_string(tdHourProf.size()) + " keys");
    }

    int64_t TdHourWarp(const std::string& key, int64_t t)
    {
        auto it = tdHourCum.find(key);
        if (it == tdHourCum.end() || simS <= 0)
        {
            return t;
        }
        const std::vector<double>& cum = it->second;
        const std::vector<double>& w = tdHourProf[key];
        const double target = (static_cast<double>(t) + 0.5) / static_cast<double>(simS) * cum.back();
        // segment boundaries replay the same walk as TdInitHour
        int64_t s = 0;
        for (size_t k = 1; k < cum.size(); ++k)
        {
            const int64_t e = Epoch(s);
            const int hr = static_cast<int>((((e % 86400) + 86400) % 86400) / 3600);
            const int64_t nxt = std::min<int64_t>(simS, s + (3600 - (((e % 3600) + 3600) % 3600)));
            if (target <= cum[k] || k + 1 == cum.size())
            {
                const double x = (target - cum[k - 1]) / std::max(1e-12, w[hr]);
                ++tdWarped;
                return std::min<int64_t>(simS - 1, std::max<int64_t>(s, s + static_cast<int64_t>(x)));
            }
            s = nxt;
        }
        return t;
    }

    // hook at the end of InitBackground (before the sort): background nuisance raises follow their hour profile
    void TdWarpPend()
    {
        TdInitHour(); // InitBackground runs before TdInit
        if (!tdOn57 || tdHourCum.empty())
        {
            return;
        }
        for (auto& p : pendAlarms)
        {
            if (!p.sched && tdHourCum.count(p.keyStr))
            {
                p.t = TdHourWarp(p.keyStr, p.t);
            }
        }
    }

    // ---------------------------------------------------------------------------------------------- 5.1 / 5.2
    struct TdKeyDef
    {
        const char* key;
        int kind;
        double typ[3], tot[3], chShare[3];
    };

    // rates per NE-day by population (net_a, net_b, net_d) (anonymised statistics):
    // typ = rate of the non-chronic NEs (5.2 on: the chronic class adds the rest), tot = all NEs
    static const std::vector<TdKeyDef>& TdKeyDefs()
    {
        static const std::vector<TdKeyDef> v = {
            {"rfu_comm_failure", TDK_UNIT, {0.0138, 0.0224, 0.0018}, {0.0209, 0.0224, 0.5775}, {0.00255, 0, 0.00978}},
            {"eth_loss_of_carrier", TDK_PORT, {0.0338, 0.0407, 0.0237}, {0.0678, 0.0407, 0.1346}, {0.01148, 0, 0.01761}},
            {"sync_holdover", TDK_SYNC, {0.0203, 0, 0}, {0.0341, 0, 0}, {0.00893, 0, 0}},
            {"temperature_extreme", TDK_TEMP, {0.0026, 0.0489, 0}, {0.0026, 0.0489, 0}, {0, 0, 0}},
            {"power_under_voltage", TDK_UV, {0.0032, 0.0180, 0.0545}, {0.0147, 0.0180, 0.0700}, {0.00383, 0, 0.00783}},
            {"protection_switch", TDK_PROT, {0.0016, 0.0086, 0.0013}, {0.0016, 0.0086, 0.0013}, {0, 0, 0}},
        };
        return v;
    }

    Quant TdChronicRateQ(const std::string& key) const
    {
        // rows per day of the chronic NEs (>= 1 row/day), quantiles p10..p99
        static const std::map<std::string, std::vector<Quant>> q = {
            {"rfu_comm_failure", {Quant::From({{0.1, 2.80}, {0.99, 2.81}}), Quant(),
                                  Quant::From({{0.1, 1.13}, {0.25, 1.2}, {0.5, 1.22}, {0.75, 1.98}, {0.9, 174}, {0.99, 277}})}},
            {"eth_loss_of_carrier", {Quant::From({{0.1, 1.21}, {0.25, 1.24}, {0.5, 1.4}, {0.75, 1.81}, {0.9, 5.02}, {0.99, 13.8}}), Quant(),
                                     Quant::From({{0.1, 1.2}, {0.25, 1.44}, {0.5, 2.04}, {0.75, 3.14}, {0.9, 10.7}, {0.99, 37.7}})}},
            {"sync_holdover", {Quant::From({{0.1, 1.2}, {0.25, 1.25}, {0.5, 1.34}, {0.75, 1.56}, {0.9, 2.18}, {0.99, 2.78}}), Quant(), Quant()}},
            {"power_under_voltage", {Quant::From({{0.1, 1.91}, {0.25, 1.98}, {0.5, 2.09}, {0.75, 3.59}, {0.9, 4.48}, {0.99, 5.02}}), Quant(),
                                     Quant::From({{0.1, 1.37}, {0.25, 1.78}, {0.5, 2.17}, {0.75, 2.43}, {0.9, 2.59}, {0.99, 2.69}})}},
            {"rsl_out_of_range", {Quant::From({{0.1, 1.41}, {0.25, 2.61}, {0.5, 8.56}, {0.75, 18.2}, {0.9, 87.1}, {0.99, 2693}}), Quant(),
                                  Quant::From({{0.1, 1.25}, {0.25, 1.48}, {0.5, 4.06}, {0.75, 5.48}, {0.9, 13.2}, {0.99, 22.4}})}},
            {"radio_lof", {Quant::From({{0.1, 1.25}, {0.25, 1.84}, {0.5, 3.08}, {0.75, 12.6}, {0.9, 47.5}, {0.99, 532}}),
                           Quant::From({{0.1, 2.44}, {0.25, 3.0}, {0.5, 3.95}, {0.75, 4.89}, {0.9, 5.45}, {0.99, 5.79}}),
                           Quant::From({{0.1, 1.3}, {0.25, 1.6}, {0.5, 2.98}, {0.75, 5.88}, {0.9, 10.4}, {0.99, 50.6}})}},
            {"radio_signal_degrade", {Quant::From({{0.1, 1.22}, {0.25, 1.74}, {0.5, 3.58}, {0.75, 10.6}, {0.9, 60.5}, {0.99, 307}}),
                                      Quant::From({{0.1, 2.36}, {0.25, 4.24}, {0.5, 7.57}, {0.75, 30.6}, {0.9, 31.6}, {0.99, 32.1}}),
                                      Quant::From({{0.1, 1.89}, {0.25, 2.32}, {0.5, 3.25}, {0.75, 6.63}, {0.9, 26.5}, {0.99, 43.4}})}},
        };
        auto it = q.find(key);
        return it == q.end() ? Quant() : it->second[static_cast<size_t>(tdPop)];
    }

    Quant TdDurDefault(int kind) const
    {
        switch (kind)
        {
        case TDK_UNIT:
        case TDK_COMM: // [DATA] Network D NE clock (Network A and Network B mask NE clears): p10 13 .. p95 120 s
            return Quant::From({{0.10, 13}, {0.25, 16}, {0.50, 26}, {0.75, 44}, {0.90, 78}, {0.95, 120}});
        case TDK_PORT:
        case TDK_PORTC: // [DATA] Network D NE clock p10-p75 14-68 s; tail capped at 1 h [ASM] (client traffic stops)
            return Quant::From({{0.10, 14}, {0.25, 15}, {0.50, 19}, {0.75, 68}, {0.90, 900}, {0.97, 3600}});
        case TDK_SYNC: // [ASM] real holdover durations are masked (Network A NE and EMS clear = raise)
            return Quant::From({{0.10, 10}, {0.50, 60}, {0.90, 600}, {0.99, 3600}});
        case TDK_TEMP: // [DATA] Network A EMS clock p50 9,624 s, p75 16,228, p90 28,383; lower tail [ASM]
            return Quant::From({{0.10, 300}, {0.25, 1800}, {0.50, 9624}, {0.75, 16228}, {0.90, 28383}});
        case TDK_UV: // [DATA] Network D NE clock p10 43 .. p95 11,600 s
            return Quant::From({{0.10, 43}, {0.25, 95}, {0.50, 360}, {0.75, 1619}, {0.90, 4899}, {0.95, 11600}});
        case TDK_DIP: // [DATA] RX level / LOF rows: Network D NE clock 1727 p50 19 s, LOF p50 14 s (>= the 10-s debounce)
            return Quant::From({{0.10, 11}, {0.50, 18}, {0.90, 60}, {0.99, 180}});
        case TDK_MSE: // [DATA] Network D NE clock degrade p50 35 s, p90 105 s
            return Quant::From({{0.10, 12}, {0.50, 35}, {0.90, 105}});
        default:
            return Quant::From({{0.5, 0}});
        }
    }

    // a uniform time over the run, 5.7-shaped when the key has a profile
    int64_t TdTime(const std::string& key, double u)
    {
        const int64_t t = std::min<int64_t>(simS - 1, static_cast<int64_t>(u * static_cast<double>(simS)));
        return tdOn57 ? TdHourWarp(key, t) : t;
    }

    void TdInitSpont()
    {
        if (!(tdOn51 || tdOn52) || simS <= 0)
        {
            return;
        }
        // NE count in Insight terms: one NE per radio link end (one per site without radio links)
        long nEnds = 0, nProt = 0;
        for (size_t i = 0; i < T.ne.size(); ++i)
        {
            if (T.ne[i].isCore)
            {
                continue;
            }
            nEnds += std::max<long>(1, static_cast<long>(siteRadio[i].size()));
            for (int l : siteRadio[i])
            {
                nProt += T.lk[l].protection == "1+1" ? 1 : 0;
            }
        }
        const double days = static_cast<double>(simS) / 86400.0;
        for (const TdKeyDef& kd : TdKeyDefs())
        {
            const std::string key = kd.key;
            const uint64_t kh = StrHash(key);
            const std::string base = "alarms.bg_spont." + key;
            const double rate = C.Num(base + (tdOn52 ? ".rate_per_ne_day" : ".rate_all_per_ne_day"), tdOn52 ? kd.typ[tdPop] : kd.tot[tdPop],
                                      tdOn52 ? "[DATA] 5.1 rate per NE-day of the non-chronic NEs"
                                             : "[DATA] 5.1 rate per NE-day, all NEs (5.2 off)");
            const double chShare = C.Num(base + ".chronic_share", kd.chShare[tdPop], "[DATA] 5.2 share of NEs with >= 1 row/day");
            const Quant chQ = C.Q(base + ".chronic_rate_per_day", TdChronicRateQ(key), "[DATA] 5.2 rows/day of the chronic NEs");
            const Quant dq = C.Q(base + ".dur_s", TdDurDefault(kd.kind), "[DATA/ASM] 5.1 physical duration");
            // protection switches: only 1+1 link ends can switch; the network total is kept (rate x NEs) [INF]
            const double scale = kd.kind == TDK_PROT ? (nProt > 0 ? static_cast<double>(nEnds) / nProt : 0.0) : 1.0;
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                if (T.ne[i].isCore)
                {
                    continue;
                }
                std::vector<int> ends = siteRadio[i];
                const bool radioOnly = kd.kind == TDK_UNIT || kd.kind == TDK_PROT;
                if (ends.empty())
                {
                    if (radioOnly)
                    {
                        continue;
                    }
                    ends.push_back(-1);
                }
                const uint64_t sid = static_cast<uint64_t>(T.ne[i].id);
                for (int l : ends)
                {
                    if (kd.kind == TDK_PROT && T.lk[l].protection != "1+1")
                    {
                        continue;
                    }
                    const double w = TdDevW(key, static_cast<int>(i), l);
                    if (w <= 0)
                    {
                        continue;
                    }
                    const uint64_t eid = sid * 1000003ULL + static_cast<uint64_t>(l + 1);
                    auto push = [&](Rng& r, bool chronic) {
                        TdEv e;
                        e.key = key;
                        e.kind = chronic ? (kd.kind == TDK_UNIT ? TDK_COMM : kd.kind == TDK_PORT ? TDK_PORTC : kd.kind) : kd.kind;
                        e.chronic = chronic;
                        e.ne = static_cast<int>(i);
                        e.link = l;
                        e.t0 = TdTime(key, r.U());
                        const double du = r.U(), uc = r.U();
                        e.t1 = kd.kind == TDK_PROT ? e.t0 + 1 : std::min<int64_t>(simS, e.t0 + std::max<int64_t>(1, std::llround(dq.At(du))));
                        e.car = (l >= 0 && T.lk[l].isRadio) ? std::min(T.lk[l].nCar - 1, static_cast<int>(uc * T.lk[l].nCar)) : 0;
                        tdEv.push_back(e);
                    };
                    if (tdOn51 && rate > 0)
                    {
                        const double perDay = std::min(kd.kind == TDK_PROT ? 1.0 : 1e9, rate * w * scale);
                        Rng r(HashSeed(cfg.seed, RK_TD_SPONT, eid, kh));
                        const int n = r.Poisson(perDay * days);
                        for (int j = 0; j < n; ++j)
                        {
                            push(r, false);
                        }
                    }
                    if (tdOn52 && chShare > 0 && chQ.Ok())
                    {
                        // chronic class: drawn per link end WITHOUT the run seed (a fixed property of the network, so
                        // make_cases can avoid it from any probe run); rates heavy-tailed from the data
                        Rng rc(HashSeed(0x7D5C0FFEEULL, RK_TD_CHRONIC, eid, kh));
                        if (rc.U() < chShare * w)
                        {
                            const double R = std::max(1.0, chQ.At(rc.U()));
                            tdChron.push_back({static_cast<int>(i), l, 0, key, R});
                            Rng r(HashSeed(cfg.seed, RK_TD_CHRONIC_EV, eid, kh));
                            const int n = r.Poisson(R * days);
                            for (int j = 0; j < n; ++j)
                            {
                                push(r, true);
                            }
                        }
                    }
                }
            }
        }
    }

    // 5.2 chronic RF emitters: a heavy-tailed class of carrier-directions whose received signal dips through the
    // RX-level (1727) threshold, or through the LOF threshold (multi-carrier or non-tree links only, so a chronic
    // flap never isolates an NE), or whose MSE rises through the degrade threshold.  Through the RF model: the dips
    // go into ov.cdAtt / ov.cdMseRise, the normal state machines raise the alarms (LOF brings interface down/up).
    void TdInitChronicRf()
    {
        if (!tdOn52 || simS <= 0)
        {
            return;
        }
        static const char* keys[3] = {"rsl_out_of_range", "radio_lof", "radio_signal_degrade"};
        const double shDef[3][3] = {{0.0344, 0, 0.0137}, {0.1046, 0.0270, 0.0646}, {0.1020, 0.0676, 0.0117}};
        const double days = static_cast<double>(simS) / 86400.0;
        for (int kx = 0; kx < 3; ++kx)
        {
            const std::string key = keys[kx];
            const uint64_t kh = StrHash(key);
            const std::string base = "alarms.chronic_rf." + key;
            const double share = C.Num(base + ".share", shDef[kx][tdPop], "[DATA] 5.2 share of NEs with >= 1 row/day");
            const Quant rq = C.Q(base + ".rate_per_day", TdChronicRateQ(key), "[DATA] 5.2 rows/day of the chronic NEs");
            const Quant dq = C.Q(base + ".dur_s", TdDurDefault(kx == 2 ? TDK_MSE : TDK_DIP), "[DATA] 5.2 dip duration");
            if (share <= 0 || !rq.Ok())
            {
                continue;
            }
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                const uint64_t sid = static_cast<uint64_t>(T.ne[i].id);
                for (int l : siteRadio[i])
                {
                    const Lk& L = T.lk[l];
                    const double w = TdDevW(key, static_cast<int>(i), l);
                    const uint64_t eid = sid * 1000003ULL + static_cast<uint64_t>(l + 1);
                    Rng rc(HashSeed(0x7D5C0FFEEULL, RK_TD_CHRONIC, eid, kh));
                    if (!(rc.U() < share * w))
                    {
                        continue;
                    }
                    const double R = std::max(1.0, rq.At(rc.U()));
                    const int car = std::min(L.nCar - 1, static_cast<int>(rc.U() * L.nCar));
                    const int ci = CdIndex(l, car, L.b == static_cast<int>(i) ? 0 : 1); // received at NE i
                    CD& c = cd[ci];
                    const double clear = c.nominal - ls[l].chronic;
                    double depth = 0;
                    int kind = TDK_DIP;
                    if (kx == 0)
                    {
                        // below the 1727 threshold, at least 3 dB above the LOF threshold.  A chronic RX-level emitter is
                        // a unit of the D1 "tight" sub-population (trigger within ~15 dB of its clear-air level): when the
                        // 0.1 draw left no room above the LOF threshold, its threshold is re-drawn from
                        // model.rsl_oor_threshold tight offsets (links.csv rsl_oor_dbm_* shows it) [INF]
                        if (c.tOor - (c.thr + 3.0) < 1.0)
                        {
                            const double tight = clear - std::max(3.0, C.oorTightOffsetQ.Ok() ? C.oorTightOffsetQ.At(rc.U()) : 8.0);
                            if (tight - (c.thr + 3.0) < 1.0)
                            {
                                continue;
                            }
                            c.tOor = tight;
                            ++tdOorTight;
                        }
                        const double room = c.tOor - (c.thr + 3.0);
                        depth = (clear - c.tOor) + std::min(room, 1.0 + 3.0 * rc.U());
                    }
                    else if (kx == 1)
                    {
                        if (L.nCar < 2 && T.TreeChild(l) >= 0)
                        {
                            continue; // a chronic flap on a single-carrier tree link would isolate the subtree
                        }
                        depth = (clear - c.thr) + 2.0 + 4.0 * rc.U();
                    }
                    else
                    {
                        kind = TDK_MSE;
                        depth = std::max(0.5, (c.mseThr - L.mseNom) + 1.0 + 2.0 * rc.U());
                    }
                    tdChron.push_back({static_cast<int>(i), l, car, key, R});
                    tdCdRate[ci] += R;
                    Rng r(HashSeed(cfg.seed, RK_TD_CHRONIC_EV, eid, kh));
                    const int n = r.Poisson(R * days);
                    for (int j = 0; j < n; ++j)
                    {
                        TdEv e;
                        e.key = key;
                        e.kind = kind;
                        e.chronic = true;
                        e.ne = static_cast<int>(i);
                        e.link = l;
                        e.car = car;
                        e.cdi = ci;
                        e.depth = depth;
                        e.t0 = TdTime(key, r.U());
                        e.t1 = std::min<int64_t>(simS, e.t0 + std::max<int64_t>(1, std::llround(dq.At(r.U()))));
                        tdEv.push_back(e);
                    }
                }
            }
        }
    }

    // a raise / clear pair written directly (chronic non-RF and 5.5 companions); state CLEARED when it ends in the run
    void TdDirect(int ne, int link, int car, int key, const std::string& keyStr, int64_t t0, int64_t dur, bool instant)
    {
        if (t0 < 0 || t0 >= simS)
        {
            return;
        }
        const int ev = Raise(ne, link, car, key, t0, instant);
        events[ev].keyStr = keyStr;
        if (!instant && dur >= 0 && t0 + dur < simS)
        {
            events[ev].cleared = t0 + dur;
        }
    }

    // state machine an event drives (masking chain key): carrier-direction index, or NE x kind
    int64_t TdRes(const TdEv& e) const
    {
        if (e.kind == TDK_DIP || e.kind == TDK_MSE)
        {
            return e.cdi;
        }
        if (e.kind == TDK_UNIT)
        {
            return CdIndex(e.link, e.car, T.lk[e.link].a == e.ne ? 1 : 0); // the dead unit's receiver
        }
        return 100000000LL + static_cast<int64_t>(e.ne) * 16 + e.kind;
    }

    // hook in Step after the faults: spontaneous (5.1) and chronic (5.2) events, outside scenario footprints
    void TdApply(int64_t t)
    {
        for (int ci : tdCdTouched)
        {
            tdCdAtt[ci] = 0;
            tdCdMse[ci] = 0;
        }
        tdCdTouched.clear();
        if (tdEv.empty())
        {
            return;
        }
        while (tdNext < tdEv.size() && tdEv[tdNext].t0 <= t)
        {
            tdAct.push_back(tdNext++);
        }
        size_t w = 0;
        for (size_t k = 0; k < tdAct.size(); ++k)
        {
            TdEv& e = tdEv[tdAct[k]];
            if (t >= e.t1)
            {
                continue;
            }
            tdAct[w++] = tdAct[k];
            const int64_t res = TdRes(e);
            bool chained = false;
            if (e.u0 < 0)
            {
                auto mu = tdMaskUntil.find(res);
                chained = mu != tdMaskUntil.end() && t < mu->second;
            }
            // [fix] D5 start rule: an event on a scenario's target or signature (D5Build) that would start
            // inside [t0 - 900, t1 + 300) is dropped (its chain successors too, as in the twin they overlap it); an
            // event that started earlier runs unchanged and nothing is cut, so the case equals the twin outside the
            // window; every other element runs exactly as in the twin
            const bool d5Hit = e.u0 < 0 && TdD5Ev(e, t);
            // [fix] release rule on D5 elements: an event already running when the window opens on its element
            // ends at t0 (its clear lies inside the window) and is never resumed
            const bool d5Run = e.u0 >= 0 && TdD5Run(e, t);
            if (chained || ov.neOff[e.ne] || d5Hit || d5Run)
            {
                int64_t& mu = tdMaskUntil[res];
                mu = std::max(mu, e.t1 + 30);
                tdChained += chained ? 1 : 0;
                // D5 / chain: dropped before it starts; a dark NE (fault or 6.4 cycle) ends a running event;
                // never resumed later
                if (e.u0 < 0)
                {
                    ++tdSkipped;
                }
                else
                {
                    ++tdCut;
                }
                e.t1 = t;
                continue;
            }
            const bool first = e.u0 < 0;
            if (first)
            {
                e.u0 = t;
                ++tdApplied[e.key];
                if (e.kind == TDK_COMM || e.kind == TDK_PORTC)
                {
                    // [fix] a directly written row carries its clear: a D5 window that opens on the element
                    // while it runs ends it at t0 (release rule), as the tick loop does for the state-machine kinds
                    const int64_t cut = D5CutAt(TdNeScope(e), true, e.ne, e.link, t, e.t1);
                    if (cut > t)
                    {
                        int64_t& mu = tdMaskUntil[res];
                        mu = std::max(mu, e.t1 + 30);
                        e.t1 = cut;
                        ++tdCut;
                    }
                }
            }
            e.u1 = t + 1;
            switch (e.kind)
            {
            case TDK_UNIT:
                UnitDead(e.link, e.car, T.lk[e.link].a == e.ne ? 0 : 1);
                break;
            case TDK_PORT:
                ov.nePort[e.ne] = 1;
                break;
            case TDK_SYNC:
                ov.neSync[e.ne] = 1;
                break;
            case TDK_TEMP:
                ov.neTemp[e.ne] = 1;
                break;
            case TDK_UV:
                ov.neUV[e.ne] = 1;
                break;
            case TDK_PROT:
                if (first)
                {
                    Raise(e.ne, e.link, 0, AK_PROT_SWITCH, t, true);
                }
                break;
            case TDK_COMM:
                if (first)
                {
                    TdDirect(e.ne, e.link, e.car + 1, AK_UNIT_COMM, "", t, e.t1 - t, false);
                }
                break;
            case TDK_PORTC:
                if (first)
                {
                    TdDirect(e.ne, e.link, 0, AK_ETH_LOC, "", t, e.t1 - t, false);
                    TdEthCompanions(e.ne, e.link, t, e.t1);
                }
                break;
            case TDK_DIP:
                ov.cdAtt[e.cdi] += e.depth;
                tdCdAtt[e.cdi] += e.depth;
                tdCdTouched.push_back(e.cdi);
                break;
            case TDK_MSE:
                ov.cdMseRise[e.cdi] += e.depth;
                tdCdMse[e.cdi] += e.depth;
                tdCdTouched.push_back(e.cdi);
                break;
            default:
                break;
            }
        }
        tdAct.resize(w);
    }

    // hook in StepNeAlarms before the pending-alarm loop
    void TdPostNe(int64_t t)
    {
        // 5.1: the state-machine raise of a spontaneous NE-scope event goes to the event's radio link end (one
        // Insight NE), not to every co-located NE
        for (size_t k : tdAct)
        {
            const TdEv& e = tdEv[k];
            if (e.u0 < 0 || e.link < 0)
            {
                continue;
            }
            const int na = e.kind == TDK_PORT ? NA_PORT : e.kind == TDK_SYNC ? NA_SYNC : e.kind == TDK_TEMP ? NA_TEMP : e.kind == TDK_UV ? NA_UV : -1;
            if (na < 0)
            {
                continue;
            }
            const AlarmFsm& f = ns[e.ne].fNe[na];
            if (f.on && f.ev >= 0 && events[f.ev].raised == t && events[f.ev].link < 0)
            {
                events[f.ev].link = e.link;
            }
        }
        // 5.5: Ethernet interface down at the Loss of Carrier raise, up at its clear (background LoC only:
        // R-19 is track TE item 6.7)
        if (!tdOn55)
        {
            return;
        }
        for (size_t n = 0; n < ns.size(); ++n)
        {
            const AlarmFsm& f = ns[n].fNe[NA_PORT];
            const bool on = f.on;
            if (on == static_cast<bool>(tdPortPrev[n]))
            {
                continue;
            }
            tdPortPrev[n] = on ? 1 : 0;
            if (D5NeStartTd(static_cast<int>(n), t, 0, 0)) // [fix] D5 NE (e5: target, signature hop ends), window
            {
                tdPortLink[n] = -2; // scenario LoC: no background companions at its clear either
                continue;
            }
            if (on)
            {
                tdPortLink[n] = f.ev >= 0 ? events[f.ev].link : -1;
                Rng r(HashSeed(cfg.seed, RK_TD_COMP, static_cast<uint64_t>(T.ne[n].id), static_cast<uint64_t>(t), 1));
                if (r.U() < tdPIfDown)
                {
                    TdDirect(static_cast<int>(n), tdPortLink[n], 0, -1, "eth_interface_down", t, 0, true);
                    ++tdIfDownN;
                }
            }
            else if (tdPortLink[n] != -2)
            {
                Rng r(HashSeed(cfg.seed, RK_TD_COMP, static_cast<uint64_t>(T.ne[n].id), static_cast<uint64_t>(t), 2));
                if (r.U() < tdPIfUp)
                {
                    TdDirect(static_cast<int>(n), tdPortLink[n], 0, -1, "eth_interface_up", t, 0, true);
                    ++tdIfUpN;
                }
            }
        }
    }

    // 5.5 companions of a directly written (chronic idle-port) Loss of Carrier
    void TdEthCompanions(int ne, int link, int64_t t0, int64_t t1)
    {
        if (!tdOn55)
        {
            return;
        }
        Rng r(HashSeed(cfg.seed, RK_TD_COMP, static_cast<uint64_t>(T.ne[ne].id), static_cast<uint64_t>(t0), 3));
        if (r.U() < tdPIfDown)
        {
            TdDirect(ne, link, 0, -1, "eth_interface_down", t0, 0, true);
            ++tdIfDownN;
        }
        if (r.U() < tdPIfUp && t1 < simS)
        {
            TdDirect(ne, link, 0, -1, "eth_interface_up", t1, 0, true);
            ++tdIfUpN;
        }
    }

    // ---------------------------------------------------------------------------------------------- 5.5
    // Physically triggered keys.  Radio excessive BER: companion of LOF episodes of background fades (lof_episode_
    // with_ber) and raised by background severely errored episodes (rate set at init so that the non-LOF share of
    // the real BER rows is reached); Radio early warning on IP20N: companion of LOF / degrade episodes; Ethernet
    // interface down / up with Loss of Carrier.  The random nuisance generator keeps only the share of each
    // promoted key that the data does not explain by its trigger (EmitPend thinning), so the background rate stays.
    // Forced / static errors of R-5, R-12, R-13, R-15, R-16 never raise BER unless --realism55ForcedBer=1 (D7).
    void TdInit55()
    {
        if (!tdOn55)
        {
            return;
        }
        const double pLofBer[3] = {0.0265, 0.1314, 0.0551}, berWithLof[3] = {0.9048, 0.4929, 0.6877};
        const double berTyp[3] = {0.0356, 0.0378, 0.0023}, berTot[3] = {0.0757, 0.0647, 0.0322};
        const double ewLof[3] = {0.1345, 0, 0}, ewMse[3] = {0.5701, 0, 0};
        const double ifDown[3] = {0.7775, 0.2869, 0.8785}, ifUp[3] = {0.8439, 0.8040, 0.8447};
        const double downWithLoc[3] = {0.9081, 0.8693, 0.6752}, upWithLoc[3] = {0.8087, 0.8088, 0.6462};
        const std::string b = "alarms.physical.";
        tdPLofBer = C.Num(b + "lof_episode_with_ber", pLofBer[tdPop], "[DATA] 5.5 share of LOF episodes with Radio excessive BER within 60 s");
        const double bwl = C.Num(b + "ber_row_with_lof", berWithLof[tdPop], "[DATA] 5.5 share of BER rows with a LOF within 60 s");
        const double rBer = C.Num(b + (tdOn52 ? "ber_rate_per_ne_day" : "ber_rate_all_per_ne_day"), tdOn52 ? berTyp[tdPop] : berTot[tdPop],
                                  "[DATA] 5.5 BER rows per NE-day (non-chronic NEs when 5.2 is on)");
        tdPEwLof = C.Num(b + "ip20n_lof_episode_with_ew", ewLof[tdPop], "[DATA] 5.5 IP20N LOF episodes with Radio early warning");
        tdPEwMse = C.Num(b + "ip20n_degrade_episode_with_ew", ewMse[tdPop], "[DATA] 5.5 IP20N degrade episodes with Radio early warning");
        tdEwChronicPerDay = C.Num(b + "ew_chronic_per_day", 1.58,
                                  "[DATA] 5.5 early-warning rows/day of a chronic Network A NE (p50): caps EW on chronic dips");
        tdPIfDown = C.Num(b + "loc_with_eth_if_down", ifDown[tdPop], "[DATA] 5.5 share of Loss of Carrier rows with Ethernet interface down");
        tdPIfUp = C.Num(b + "loc_with_eth_if_up", ifUp[tdPop], "[DATA] 5.5 share of Loss of Carrier rows with Ethernet interface up");
        tdBerDurQ = C.Q(b + "ber_dur_s", Quant::From({{0.10, 12}, {0.25, 13}, {0.50, 16}, {0.75, 22}, {0.90, 39}, {0.95, 57}, {0.99, 134}}),
                        "[DATA] 5.5 BER duration, Network D NE clock (Network A and Network B mask NE clears)");
        tdLofBerLagQ = C.Q(b + "lof_to_ber_lag_s", Quant::From({{0.10, -5}, {0.25, 1}, {0.50, 6}, {0.75, 18}, {0.90, 38}, {0.99, 59}}),
                           "[DATA] 5.5 Network A LOF -> BER lag");
        // BER from background errors: an ES burst of the G.826 background model that holds an SES raises BER with
        // probability p; p = (BER rate x share without LOF) / (SES-bearing bursts per NE-day in clear air:
        // g826.es_given_depth at 0 dB, model.ses_per_es_burst, receiving carriers per radio link end) [INF]
        long nEnds = 0, nCdRx = 0, nIp20n = 0;
        for (size_t i = 0; i < T.ne.size(); ++i)
        {
            for (int l : siteRadio[i])
            {
                ++nEnds;
                nCdRx += T.lk[l].nCar;
                nIp20n += TdDev(EndDev(static_cast<int>(i), l)) == "IP20N" ? 1 : 0;
            }
        }
        const double cdPerEnd = nEnds > 0 ? static_cast<double>(nCdRx) / nEnds : 1.0;
        const double P0 = std::min(0.999, std::max(1e-9, C.esGivenDepth.At(0)));
        const double sesBurstCdDay = 86400.0 * (-std::log(1 - P0) / 900.0) * std::max(1e-6, C.sesPerEsBurst);
        tdPBerErr = std::min(1.0, std::max(0.0, rBer * (1 - bwl) / std::max(1e-9, sesBurstCdDay * cdPerEnd)));
        C.Rec("alarms.physical.p_ber_given_ses_burst", "derived", "[INF] 5.5 BER rate x (1 - ber_row_with_lof) / SES bursts per NE-day",
              Fmt(tdPBerErr, 4));
        // early warning (IP20N): the real per-episode shares are taken on IP20N, which rarely degrades in the real data;
        // the simulated RF model degrades every device alike, so p is capped at the typical EW rate of an IP20N end
        // divided by the background fade episodes per link-day of this run [INF]; chronic dip emitters get
        // ew_chronic_per_day / their dip rate (real chronic EW NEs: 1.2-26 rows/day)
        const double ewTyp[3] = {0.0076, 0, 0};
        const double rEw = C.Num(b + "ew_rate_per_ne_day", ewTyp[tdPop], "[DATA] 5.5 Radio early warning rows per NE-day, non-chronic NEs");
        long nFades = 0, nRadio = 0;
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            if (T.lk[l].isRadio)
            {
                ++nRadio;
                nFades += static_cast<long>(ls[l].fades.size());
            }
        }
        const double days = std::max(1e-9, static_cast<double>(simS) / 86400.0);
        const double rEp = nRadio > 0 ? std::max(0.05, nFades / (nRadio * days)) : 1.0;
        const double rEwEnd = nIp20n > 0 ? rEw * static_cast<double>(nEnds) / nIp20n : 0.0;
        tdPEwChronicCap = std::min(1.0, rEwEnd / rEp);
        tdPEwLof = std::min(tdPEwLof, tdPEwChronicCap);
        tdPEwMse = std::min(tdPEwMse, tdPEwChronicCap);
        C.Rec("alarms.physical.p_ew_episode", "derived", "[INF] 5.5 min(data share, IP20N typical EW rate / fade episodes per link-day)",
              Fmt(tdPEwMse, 4));
        tdBbePrev.assign(cd.size(), 0);
        // random nuisance keep share of the promoted keys
        tdKeep["radio_excessive_ber"] = C.Num(b + "keep.radio_excessive_ber", 0.0, "[INF] 5.5 BER fully triggered (LOF + SES episodes)");
        tdKeep["radio_early_warning"] = C.Num(b + "keep.radio_early_warning", 0.103, "[DATA] 5.5 1 - share of early warning rows with LOF (0.897)");
        tdKeep["eth_interface_down"] = C.Num(b + "keep.eth_interface_down", 1 - downWithLoc[tdPop], "[DATA] 5.5 1 - share of interface down rows with LoC");
        tdKeep["eth_interface_up"] = C.Num(b + "keep.eth_interface_up", 1 - upWithLoc[tdPop], "[DATA] 5.5 1 - share of interface up rows with LoC");
        tdLofPrev.assign(cd.size(), 0);
        tdMsePrev.assign(cd.size(), 0);
        tdForcedPrev.assign(cd.size(), 0);
        tdForcedEv.assign(cd.size(), -1);
        tdForcedLast.assign(cd.size(), -1);
        tdPortPrev.assign(ns.size(), 0);
        tdPortLink.assign(ns.size(), -1);
    }

    // hook at the top of EmitPend: the random nuisance generator keeps only the unexplained share of a promoted key
    bool TdThin(const PendAlarm& p)
    {
        if (!tdOn55 || p.sched)
        {
            return false;
        }
        auto it = tdKeep.find(p.keyStr);
        if (it == tdKeep.end())
        {
            return false;
        }
        if (TdU(HashSeed(cfg.seed, RK_TD_COMP, static_cast<uint64_t>(T.ne[p.ne].id), static_cast<uint64_t>(p.t), StrHash(p.keyStr))) < it->second)
        {
            return false;
        }
        ++tdThinned;
        return true;
    }

    void TdRadioKey(const CD& c, const std::string& key, int64_t t0, double u)
    {
        const int64_t dur = static_cast<int64_t>(std::llround(std::max(0.0, tdBerDurQ.At(u))));
        TdDirect(c.rxNe, c.link, c.car + 1, -1, key, std::max<int64_t>(0, t0), dur, false);
    }

    // hook in Step after StepRF: LOF / degrade / SES-episode onsets of this second
    void TdPostRF(int64_t t)
    {
        if (!tdOn55)
        {
            return;
        }
        for (size_t i = 0; i < cd.size(); ++i)
        {
            const CD& c = cd[i];
            const Lk& L = T.lk[c.link];
            if (!L.isRadio)
            {
                continue;
            }
            const bool lofOn = c.fLof.on, mseOn = c.fMse.on;
            const bool lofUp = lofOn && !tdLofPrev[i], mseUp = mseOn && !tdMsePrev[i];
            // a new ES burst of the background error model started this second (its BBE per second is redrawn) and
            // it holds an SES
            const bool burstSes = c.bbePerSec != tdBbePrev[i] && c.sesAt > 0 && !c.lof && !ov.neOff[c.rxNe];
            tdLofPrev[i] = lofOn;
            tdMsePrev[i] = mseOn;
            tdBbePrev[i] = c.bbePerSec;
            // [fix] without the alarm-silent faults' overlays (P-5 / P-29: cdEsShareNS, cdMseRiseSil): their
            // background companions run as in the twin; identical without a silent fault
            const bool forcedNow = ov.cdEsShareNS[i] > 0 || (ov.cdMseRise[i] - ov.cdMseRiseSil[i] - tdCdMse[i]) > 1e-9 ||
                                   (ov.cdAtt[i] - tdCdAtt[i]) > 1e-9;
            if (cfg.realism55ForcedBer)
            {
                // D7 opt-in: forced / static errors of a scenario raise BER while they last (clear 60 s after)
                const bool err = forcedNow && c.es;
                if (err && tdForcedEv[i] < 0)
                {
                    tdForcedEv[i] = Raise(c.rxNe, c.link, c.car + 1, -1, t);
                    events[tdForcedEv[i]].keyStr = "radio_excessive_ber";
                    ++tdBerForced;
                }
                if (err)
                {
                    tdForcedLast[i] = t;
                }
                else if (tdForcedEv[i] >= 0 && t - tdForcedLast[i] >= 60)
                {
                    Clear(tdForcedEv[i], t);
                    tdForcedEv[i] = -1;
                }
            }
            if (!(lofUp || mseUp || burstSes) || forcedNow)
            {
                continue;
            }
            if (D5LinkStart(c.link, t, kD5Pre, kD5Post)) // [fix] D5 signature hop, start rule
            {
                continue;
            }
            Rng r(HashSeed(cfg.seed, RK_TD_COMP, static_cast<uint64_t>(i), static_cast<uint64_t>(t), 10));
            const bool ip20n = TdDev(EndDev(c.rxNe, c.link)) == "IP20N";
            // a chronic dip emitter raises early warning at about the real chronic rate, not once per dip
            const bool chronicEp = tdCdAtt[i] > 0 || tdCdMse[i] > 0;
            const double ewScale = (chronicEp && tdCdRate[i] > 0) ? std::min(1.0, tdEwChronicPerDay / tdCdRate[i]) : 1.0;
            if (lofUp && c.lofFade)
            {
                const double u1 = r.U(), u2 = r.U(), u3 = r.U(), u4 = r.U();
                if (u1 < tdPLofBer)
                {
                    TdRadioKey(c, "radio_excessive_ber", t + static_cast<int64_t>(std::llround(tdLofBerLagQ.At(u2))), u3);
                    ++tdBerLof;
                }
                if (ip20n && u4 < tdPEwLof * ewScale)
                {
                    TdRadioKey(c, "radio_early_warning", t, r.U());
                    ++tdEwN;
                }
            }
            if (mseUp && ip20n && r.U() < tdPEwMse * ewScale)
            {
                TdRadioKey(c, "radio_early_warning", t, r.U());
                ++tdEwN;
            }
            if (burstSes && r.U() < tdPBerErr)
            {
                TdRadioKey(c, "radio_excessive_ber", t, r.U());
                ++tdBerErr;
            }
        }
    }

    // ---------------------------------------------------------------------------------------------- truth, manifest
    void TdTruth()
    {
        for (const TdEv& e : tdEv)
        {
            if (e.u0 < 0 || e.kind == TDK_DIP || e.kind == TDK_MSE)
            {
                continue;
            }
            std::ostringstream os;
            const int other = e.link >= 0 ? (T.lk[e.link].a == e.ne ? T.lk[e.link].b : T.lk[e.link].a) : -1;
            os << "{\"id\":\"BG\",\"kind\":\"" << (e.chronic ? "chronic_" : "spont_") << e.key << "\",\"target\":\""
               << (e.link >= 0 ? T.lk[e.link].id : std::to_string(T.ne[e.ne].id)) << "\",\"t0\":" << e.u0 << ",\"t1\":"
               << std::min(simS, std::max(e.u1, e.u0 + 1)) << ",\"params\":{\"ne\":" << T.ne[e.ne].id << ",\"step\":\""
               << (e.chronic ? "5.2" : "5.1") << "\"},\"affected_ne_ids\":[" << T.ne[e.ne].id
               << ((e.kind == TDK_UNIT && other >= 0) ? "," + std::to_string(T.ne[other].id) : std::string()) << "],\"affected_link_ids\":["
               << (e.link >= 0 ? "\"" + T.lk[e.link].id + "\"" : std::string()) << "],\"root_ne_ids\":[" << T.ne[e.ne].id
               << "],\"root_link_ids\":[]}";
            truthBg.push_back(os.str());
        }
        for (const TdChronic& c : tdChron)
        {
            std::ostringstream os;
            os << "{\"id\":\"BG\",\"kind\":\"chronic_emitter\",\"target\":\""
               << (c.link >= 0 ? T.lk[c.link].id : std::to_string(T.ne[c.ne].id)) << "\",\"t0\":0,\"t1\":" << simS
               << ",\"params\":{\"key\":\"" << c.key << "\",\"ne\":" << T.ne[c.ne].id << ",\"carrier\":" << (c.car + 1)
               << ",\"rate_per_day\":" << Fmt(c.rate, 2) << ",\"step\":\"5.2\"},\"affected_ne_ids\":[" << T.ne[c.ne].id
               << "],\"affected_link_ids\":[" << (c.link >= 0 ? "\"" + T.lk[c.link].id + "\"" : std::string())
               << "],\"root_ne_ids\":[" << T.ne[c.ne].id << "],\"root_link_ids\":["
               << (c.link >= 0 ? "\"" + T.lk[c.link].id + "\"" : std::string()) << "]}";
            truthBg.push_back(os.str());
        }
    }

    void TdManifest(std::ostream& f) const
    {
        f << ",\"td\":{\"lost_contact\":{\"on\":" << (tdOn11 ? "true" : "false") << ",\"cycle_s\":" << Fmt(tdLcCycle, 1)
          << ",\"early_share\":" << Fmt(tdLcEarly, 3) << ",\"detect_p50_s\":" << Fmt(tdLcDetQ.Ok() ? tdLcDetQ.At(0.5) : 0, 1)
          << ",\"per_hop_s\":" << Fmt(tdLcPerHop, 1) << ",\"raised\":" << tdLcRaised << ",\"cleared\":" << tdLcCleared
          << ",\"cancelled_before_detection\":" << tdLcCancelled << ",\"footprint_kept_base\":" << tdLcFootKept << ",\"capped_to_window\":" << tdLcCapped
          << ",\"early_clears\":" << tdLcEarlyN << ",\"flap_anchored\":" << tdLcAnchored << "},\"spont\":{\"on\":" << (tdOn51 ? "true" : "false") << ",\"applied\":{";
        bool first = true;
        for (const auto& kv : tdApplied)
        {
            f << (first ? "" : ",") << "\"" << kv.first << "\":" << kv.second;
            first = false;
        }
        f << "},\"skipped_on_scenario\":" << tdSkipped << ",\"ended_by_scenario\":" << tdCut << ",\"dropped_in_mask_chain\":" << tdChained << "},\"chronic\":{\"on\":" << (tdOn52 ? "true" : "false")
          << ",\"emitters\":" << tdChron.size() << ",\"device_from_catalog\":" << tdDevCatalog << ",\"oor_threshold_tightened\":" << tdOorTight << "},\"physical\":{\"on\":" << (tdOn55 ? "true" : "false")
          << ",\"ber_from_lof\":" << tdBerLof << ",\"ber_from_ses\":" << tdBerErr << ",\"p_ber_given_ses_burst\":" << Fmt(tdPBerErr, 4) << ",\"p_ew_episode\":" << Fmt(tdPEwMse, 4)
          << ",\"early_warning\":" << tdEwN << ",\"eth_if_down\":" << tdIfDownN << ",\"eth_if_up\":" << tdIfUpN
          << ",\"nuisance_thinned\":" << tdThinned << ",\"ber_forced_optin\":" << tdBerForced
          << "},\"hour_profiles\":{\"on\":" << (tdOn57 ? "true" : "false") << ",\"keys\":" << tdHourProf.size()
          << ",\"warped\":" << tdWarped << "}}";
    }
    // [TD] end of block

    // ==================================================================== [TE] realism v2, track TE (scenario companions)
    // 6.4 power cycles: boot phase after power returns (every outage), short outage option dur_s (R-2, R-7, N-4),
    //     background short power cycles at the calibrated power-up rate (labelled BG power_cycle in truth.json).
    // 6.5 battery hold: R-14 mains (under voltage first, dark after a hold cut below the window), precursor=true option
    //     for R-7 / N-4, background power_under_voltage (32000) restored on its own stream.
    // 6.6 R-17: LOF also at the unit's NE, RFU reset (1721) at each reboot restart, mode=comm (1703 only), mode=rx
    //     (receive side of the unit dead: own LOF and 1703, the far end keeps receiving; one RFU reset attempt
    //     model.reboot_off_s after the onset does not recover it), mode=mix (drawn per population).
    // 6.7 Loss of Carrier raised by the state machine (R-19): Ethernet interface down / up with the real share.
    // 6.8 R-6 1+1: switchover at both ends, each end 0..offset_max_s after the switch (Network A 7 s).
    // 6.9 R-3 extra demand follows the daily shape, >= 1.1 x the path bottleneck; R-4 cap = min(rate_mbps,
    //     0.5 x the hop's lowest demand so far in the window), so it always binds.
    // Every behaviour sits behind RealismOn("6.x") (off under --legacy=1 and for the steps in --realismSkip).
    struct TeCycle
    {
        int ne;
        int64_t s, e;      // power off in [s, e); the boot phase (6.4) follows
        bool radio = true; // false: controller restart, management lost for off + boot, radios keep running
    };

    struct TeState
    {
        bool init = false, on64 = false, on65 = false, on66 = false, on67 = false, on68 = false, on69 = false;
        double bootS = 0, holdMaxShare = 0.5, ifShare = 0.8, offMaxS = 30, r3Floor = 1.1, r4Share = 0.5;
        Quant holdQ, bgOffQ;
        double bgRadioShare = 1;
        std::vector<std::pair<std::string, double>> mix;
        std::vector<TeCycle> cycles;
        std::vector<int64_t> bootEnd;
        std::vector<char> offPrev, gaspPrev, unitComm;
        std::vector<std::pair<int64_t, int>> puPend; // power-ups raised later (realism_6_4.powerup_lag_s > 0)
        int64_t puLag = 0;
        std::map<int, double> r3Cb, r4Min;
        std::map<int, std::vector<std::pair<int, bool>>> r4Sites;
        long nCycles = 0, nBoots = 0, nUvBg = 0, nUvPre = 0, nRfuReset = 0, nEthIf = 0, nHold = 0;
        double bgUvShare = 0;
    };
    TeState te;

    static double TeU(uint64_t h)
    {
        return static_cast<double>(h >> 11) * (1.0 / 9007199254740992.0);
    }

    int TeRaiseStr(int ne, int link, int car, const char* key, int64_t t, bool instant)
    {
        int ev = Raise(ne, link, car, -1, t, instant);
        events[ev].keyStr = key;
        return ev;
    }

    // switches and calibration (called before the faults are parsed: 6.6 mode=mix is drawn in Footprint)
    void TeInit()
    {
        TeState& s = te;
        s.on64 = RealismOn("6.4");
        s.on65 = RealismOn("6.5");
        s.on66 = RealismOn("6.6");
        s.on67 = RealismOn("6.7");
        s.on68 = RealismOn("6.8");
        s.on69 = RealismOn("6.9");
        if (cfg.legacy)
        {
            return;
        }
        s.init = true;
        const size_t N = T.ne.size();
        s.bootEnd.assign(N, -1);
        s.offPrev.assign(N, 0);
        s.gaspPrev.assign(N, 0);
        s.unitComm.assign(cd.size(), 0);
        // 6.4 defaults = Network A; the boot time is an inference
        s.bootS = std::max(0.0, C.Num("realism_6_4.boot_s", 165,
                                      "[INF] 6.4 boot (dark to radios and management): Network B radio dark p50 169 s with the "
                                      "power-up 122 s before it, Network D 330 s with the power-up 167 s before it"));
        s.bgOffQ = C.Q("realism_6_4.bg_off_s_q",
                       Quant::From({{0.10, 5}, {0.25, 33}, {0.50, 84}, {0.75, 181}, {0.90, 374}, {0.95, 508}}),
                       "[INF] 6.4 background power-off length: Network A neighbour LOF -> power-up (p50 105 s) minus "
                       "boot_s + powerup_lag_s");
        s.puLag = std::llround(C.Num("realism_6_4.powerup_lag_s", -144,
                                     "[INF] 6.4 power-up time relative to the end of the boot (Network B -122, Network D -167 s; Network A mean)"));
        s.bgRadioShare = std::min(1.0, std::max(0.0, C.Num("realism_6_4.bg_radio_share", 0.7205,
                                                           "[DATA] 6.4 Network A power-ups with a neighbour LOF in the 15 "
                                                           "min before (rest: controller restart, management only)")));
        s.holdQ = C.Q("realism_6_5.hold_s_q",
                      Quant::From({{0.10, 43}, {0.25, 95}, {0.50, 361}, {0.75, 1627}, {0.90, 5070}, {0.95, 12206}}),
                      "[DATA] 6.5 Network D Under voltage CLEARED duration (NE clock)");
        s.holdMaxShare = std::min(0.95, std::max(0.0, C.Num("realism_6_5.hold_max_share", 0.5,
                                                            "[ASM] 6.5 battery hold cut at this share of the outage")));
        s.bgUvShare = std::min(1.0, std::max(0.0, C.Num("realism_6_5.bg_cycle_uv_share", 0.0179,
                                                        "[DATA] 6.5 Network A power-ups with under voltage in the 4 h "
                                                        "before (battery hold)")));
        s.ifShare = std::min(1.0, std::max(0.0, C.Num("realism_6_7.if_share", 0.7723,
                                                      "[DATA] 6.7 Network A Loss of Carrier with Ethernet interface down "
                                                      "within 60 s")));
        s.offMaxS = std::max(0.0, C.Num("realism_6_8.offset_max_s", 7,
                                        "[DATA] 6.8 per-end switchover offset 0..max: Network A far-end lag p90 7 s"));
        s.r3Floor = std::max(0.0, C.Num("realism_6_9.r3_floor", 1.1, "[ASM] 6.9 R-3 extra demand >= this x bottleneck"));
        s.r4Share = std::min(1.0, std::max(0.01, C.Num("realism_6_9.r4_share", 0.5,
                                                       "[ASM] 6.9 R-4 cap <= this x the hop's lowest demand")));
        if (const JVal* m = C.Find("realism_6_6.mode_mix"); m && m->t == JVal::OBJ)
        {
            for (const auto& kv : m->o)
            {
                if (kv.second.IsNum() && kv.second.Num() > 0 &&
                    (kv.first == "dead" || kv.first == "reboot" || kv.first == "pa_off" || kv.first == "one_carrier" ||
                     kv.first == "comm" || kv.first == "rx"))
                {
                    s.mix.emplace_back(kv.first, kv.second.Num());
                }
            }
        }
        const bool mixCal = !s.mix.empty();
        if (!mixCal)
        {
            s.mix = {{"reboot", 0.2038}, {"rx", 0.6675}, {"dead", 0.0293}, {"comm", 0.0994}};
        }
        C.Rec("realism_6_6.mode_mix", mixCal ? "calib" : "fallback",
              mixCal ? "" : "[DATA] 6.6 Network A 1703: own LOF 0.90, far LOF 0.23, RFU reset 0.87 (rx = own - far, reboot = reset - rx)",
              std::to_string(s.mix.size()) + " modes");
    }

    // 6.6: mode=mix draws the R-17 mode from the population's mix (truth.json then carries the drawn mode)
    void TeP17Mode(Fault& f)
    {
        const std::string m0 = f.S("mode");
        if (m0 != "mix" && m0 != "comm" && m0 != "rx")
        {
            return;
        }
        if (!te.on66)
        {
            // the option modes belong to step 6.6: with the step off (--realismSkip=6.6) the case runs as mode=dead
            Warn("fault '" + f.spec + "': mode=" + m0 + " needs realism step 6.6, which is off: runs as mode=dead");
            f.p["mode"] = "dead";
            f.notes.push_back("realism 6.6 off: mode=" + m0 + " ran as mode=dead");
            return;
        }
        if (m0 != "mix")
        {
            return;
        }
        std::string m = "dead";
        double tot = 0;
        for (const auto& kv : te.mix)
        {
            tot += kv.second;
        }
        if (tot > 0)
        {
            const double u = TeU(HashSeed(cfg.seed, RK_TE_P17, static_cast<uint64_t>(f.idx))) * tot;
            double acc = 0;
            for (const auto& kv : te.mix)
            {
                acc += kv.second;
                m = kv.first;
                if (u < acc)
                {
                    break;
                }
            }
        }
        f.p["mode"] = m;
        f.notes.push_back("realism 6.6: mode=mix drew mode=" + m);
        if (m == "one_carrier" && f.tk != TK_CARRIER)
        {
            f.car = T.lk[f.link].nCar - 1; // last carrier, as ParseFaults does for one_carrier
        }
    }

    // [fix] D5 NEs of fault i for TE background: n5 (target NEs) and, for 6.4 power cycles, the ends of the
    // signature hops l5 (a cycle takes every hop of the NE down); was: roots, affected NEs, ends of every affected
    // link, groups and radius (N-6 g:all blocked all TE background network-wide)
    std::set<int> TeD5Nes(size_t i, bool linkEnds) const
    {
        std::set<int> s;
        if (i >= d5.size() || d5[i].silent) // [fix] no TE background exclusion for an alarm-silent fault
        {
            return s;
        }
        s = d5[i].n5;
        if (linkEnds)
        {
            s.insert(d5[i].m5.begin(), d5[i].m5.end()); // [fix] R-18: a cycle takes the NE's management down
            for (int l : d5[i].l5)
            {
                s.insert(T.lk[l].a);
                s.insert(T.lk[l].b);
            }
        }
        return s;
    }

    // background noise never on a scenario's NEs inside its window (+-900 s; D5)
    bool TeBusy(const std::vector<std::set<int>>& fn, int ne, int64_t a, int64_t b) const
    {
        for (size_t i = 0; i < faults.size(); ++i)
        {
            const Fault& f = faults[i];
            const int64_t f1 = (f.id == "P-16" && f.S("drift") == "ramp") ? simS : std::min(simS, f.t1);
            (void)b; // [fix] start rule: a cycle / under-voltage episode that starts before t0 - 900 runs
            if (a >= f.t0 - 900 && a < f1 + 900 && fn[i].count(ne))
            {
                return true;
            }
        }
        return false;
    }

    // 6.4 background power cycles and 6.5 background under voltage (first second: the faults are parsed)
    void TeBackground()
    {
        TeState& s = te;
        std::vector<std::set<int>> fn, fnUv; // [fix] D5 sets: power cycles / NE-scope under voltage
        for (size_t i = 0; i < faults.size(); ++i)
        {
            fn.push_back(TeD5Nes(i, true));
            fnUv.push_back(i < d5.size() && !d5[i].silent ? d5[i].e5 : std::set<int>()); // [fix] 6.5 on e5 (n5 + ends of l5); none when silent
        }
        const int64_t boot = std::llround(s.bootS);
        if (s.on64)
        {
            double rate = 0;
            for (const char* k : {"unit_power_up", "unit_power_up_32004"})
            {
                auto it = C.alarmRate.find(k);
                rate += it != C.alarmRate.end() ? it->second : 0.0;
            }
            rate = std::max(0.0, C.Num("realism_6_4.bg_rate_per_ne_day", rate,
                                       "[DATA] 6.4 calibrated power-up rate (unit_power_up + unit_power_up_32004)"));
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                if (T.ne[i].isCore)
                {
                    continue; // [ASM] the core site keeps its power
                }
                const uint64_t id = static_cast<uint64_t>(T.ne[i].id);
                Rng r(HashSeed(cfg.seed, RK_TE_PWR, id));
                const int n = r.Poisson(rate * static_cast<double>(simS) / 86400.0);
                for (int j = 0; j < n; ++j)
                {
                    TeCycle c;
                    c.ne = static_cast<int>(i);
                    c.s = static_cast<int64_t>(r.U() * static_cast<double>(simS));
                    c.e = c.s + std::max<int64_t>(1, std::llround(s.bgOffQ.At(r.U())));
                    c.radio = r.U() < s.bgRadioShare;
                    // 6.5: a share of the power cycles is preceded by under voltage (battery hold before the cut);
                    // drawn whether or not 6.5 is on, so 6.4 cycles do not move with --realismSkip=6.5
                    const bool uvPre = r.U() < s.bgUvShare && s.on65;
                    const double uh = r.U();
                    const int64_t uvT = uvPre ? std::max<int64_t>(0, c.s - std::max<int64_t>(1, std::llround(s.holdQ.At(uh)))) : c.s;
                    if (TeBusy(fn, c.ne, uvT, c.e + boot))
                    {
                        continue;
                    }
                    s.cycles.push_back(c);
                    if (uvPre && uvT < c.s)
                    {
                        PendAlarm p; // site level (every co-located NE), cleared when the NE is back (re-sync)
                        p.t = uvT;
                        p.dur = c.e + (c.radio ? boot : TeCtlBoot()) - uvT;
                        p.state = 1;
                        p.ne = c.ne;
                        p.key = -1;
                        p.keyStr = "power_under_voltage";
                        p.pairCreated = false;
                        pendAlarms.push_back(p);
                        ++s.nUvPre;
                    }
                    std::ostringstream os;
                    os << "{\"id\":\"BG\",\"kind\":\"power_cycle\",\"target\":\"" << T.ne[i].id << "\",\"t0\":" << uvT
                       << ",\"t1\":" << std::min(simS, c.e + (c.radio ? boot : TeCtlBoot()))
                       << ",\"params\":{\"off_s\":" << (c.e - c.s)
                       << ",\"boot_s\":" << boot << ",\"radio\":" << (c.radio ? 1 : 0) << ",\"uv_hold_s\":" << (c.s - uvT)
                       << "},\"affected_ne_ids\":[" << T.ne[i].id << "],\"affected_link_ids\":[],\"root_ne_ids\":["
                       << T.ne[i].id << "],\"root_link_ids\":[]}";
                    truthBg.push_back(os.str());
                }
            }
            s.nCycles = static_cast<long>(s.cycles.size());
        }
        auto ru = C.alarmRate.find("power_under_voltage");
        if (s.on65 && ru != C.alarmRate.end() && ru->second > 0)
        {
            // the B7 de-dup skips this table key in the Poisson background; it is drawn here on its own stream with
            // the same placement rule as other NE-scope keys (one radio link end per event, site rate x link ends)
            const std::string key = "power_under_voltage";
            auto qd = C.alarmDur.find(key);
            const Quant q = qd != C.alarmDur.end() ? qd->second : Quant();
            const bool neScope = IsNeScope(key);
            for (size_t i = 0; i < T.ne.size(); ++i)
            {
                const uint64_t id = static_cast<uint64_t>(T.ne[i].id);
                const int k = (neScope && !siteRadio.empty()) ? static_cast<int>(siteRadio[i].size()) : 0;
                Rng r(HashSeed(cfg.seed, RK_TE_UVBG, id));
                const int n = r.Poisson(ru->second * std::max(1, k) * static_cast<double>(simS) / 86400.0);
                for (int j = 0; j < n; ++j)
                {
                    PendAlarm p;
                    p.t = static_cast<int64_t>(r.U() * static_cast<double>(simS));
                    p.dur = q.Ok() ? static_cast<int64_t>(q.At(r.U())) : 0;
                    p.ne = static_cast<int>(i);
                    p.key = -1;
                    p.keyStr = key;
                    p.pairCreated = false;
                    DrawAlarmState(p, HashSeed(cfg.seed, RK_TE_UVBG, id, static_cast<uint64_t>(j) + 1));
                    if (k > 0)
                    {
                        p.link = siteRadio[i][HashSeed(cfg.seed, RK_TE_UVBG, id, static_cast<uint64_t>(j) + 1, 7) %
                                              static_cast<uint64_t>(k)];
                    }
                    if (TeBusy(fnUv, p.ne, p.t, p.t + std::max<int64_t>(0, p.dur)))
                    {
                        continue;
                    }
                    if (p.dur > 0 || p.state == 2)
                    {
                        // [fix] release rule: an episode running when a D5 window opens on its NE ends at t0 (an
                        // open episode, state 2, runs to the end of the run: it becomes a cleared one, ending at t0)
                        for (size_t fi = 0; fi < faults.size() && fi < fnUv.size(); ++fi)
                        {
                            if (fi < d5.size() && d5[fi].silent)
                            {
                                continue; // [fix] no release rule for an alarm-silent scenario
                            }
                            const int64_t f0 = faults[fi].t0;
                            const int64_t pe = p.state == 2 ? simS : p.t + p.dur;
                            if (fnUv[fi].count(p.ne) && f0 > p.t && f0 < pe)
                            {
                                p.state = p.state == 2 ? 1 : p.state;
                                p.dur = f0 - p.t;
                            }
                        }
                    }
                    pendAlarms.push_back(p);
                    ++s.nUvBg;
                }
            }
        }
        if (s.nUvBg + s.nUvPre > 0)
        {
            // second 0, before the first StepNeAlarms: nothing is emitted yet, the old order of equal times is kept
            std::stable_sort(pendAlarms.begin(), pendAlarms.end(),
                             [](const PendAlarm& x, const PendAlarm& y) { return x.t < y.t; });
        }
    }

    // per second, after the faults: 6.6 mode=comm flags, 6.4 background power cycles and the boot phase
    void TeApply(int64_t t)
    {
        TeState& s = te;
        if (!s.init)
        {
            return;
        }
        if (t == 0 && cfg.background)
        {
            TeBackground();
        }
        if (s.on66)
        {
            std::fill(s.unitComm.begin(), s.unitComm.end(), 0);
            for (const auto& f : faults)
            {
                if (f.id != "P-17" || (f.S("mode") != "comm" && f.S("mode") != "rx"))
                {
                    continue;
                }
                const bool rx = f.S("mode") == "rx";
                for (int k = 0; k < T.lk[f.link].nCar; ++k)
                {
                    if (f.car >= 0 && f.car != k)
                    {
                        continue;
                    }
                    const int c = CdIndex(f.link, k, 1 - f.dirAB); // received at the unit's NE
                    if (!Active(f, t))
                    {
                        continue;
                    }
                    (rx ? ov.cdRxDead[c] : s.unitComm[c]) = 1;
                    if (rx && t == f.t0 + static_cast<int64_t>(C.rebootOffS) && !ov.neOff[f.fromNe])
                    {
                        TeRaiseStr(f.fromNe, f.link, k + 1, "rfu_reset", t, true); // the IDU's reset attempt fails
                        ++s.nRfuReset;
                    }
                }
            }
        }
        if (s.on64)
        {
            for (auto& pp : s.puPend)
            {
                if (pp.second >= 0 && pp.first <= t)
                {
                    Raise(pp.second, -1, 0, AK_POWER_FAIL, t, true);
                    pp.second = -1;
                }
            }
            const int64_t boot = std::llround(s.bootS);
            const int64_t ctl = TeCtlBoot(); // controller back (= its power-up) after a controller restart
            for (const auto& c : s.cycles)
            {
                if (c.radio && t >= c.s && t < c.e)
                {
                    ov.neOff[c.ne] = 1;
                    ov.neGasp[c.ne] = 1;
                }
                else if (!c.radio && t >= c.s && t < c.e + ctl)
                {
                    ov.neMgmtOff[c.ne] = 1; // controller restart: management lost, traffic and radios keep running
                }
                else if (!c.radio && t == c.e + ctl && !ov.neOff[c.ne])
                {
                    Raise(c.ne, -1, 0, AK_POWER_FAIL, t, true); // unit_power_up when the controller is back
                }
            }
            for (size_t n = 0; n < T.ne.size(); ++n)
            {
                if (ov.neOff[n])
                {
                    s.offPrev[n] = 1;
                    s.gaspPrev[n] = ov.neGasp[n];
                    s.bootEnd[n] = -1;
                    continue;
                }
                if (s.offPrev[n])
                {
                    s.offPrev[n] = 0; // power is back: the NE boots, still dark to radios and management
                    s.bootEnd[n] = t + boot;
                    ++s.nBoots;
                }
                if (s.bootEnd[n] > t)
                {
                    ov.neOff[n] = 1;
                    ov.neGasp[n] = s.gaspPrev[n];
                }
            }
        }
        if (t + 1 == simS)
        {
            std::cout << "[TE] bg_power_cycles " << s.nCycles << " boots " << s.nBoots << " bg_under_voltage " << s.nUvBg
                      << " bg_uv_precursor " << s.nUvPre << " battery_holds " << s.nHold << " rfu_reset " << s.nRfuReset
                      << " eth_if " << s.nEthIf << std::endl;
        }
    }

    // 6.4: controller boot = boot_s + powerup_lag_s (the unit logs its power-up when the controller is back; the
    // radios need the whole boot_s). A controller restart (background, radio = false) is managed again from then on.
    int64_t TeCtlBoot() const
    {
        const int64_t boot = std::llround(te.bootS);
        return std::max<int64_t>(0, boot + std::max<int64_t>(te.puLag, -boot));
    }

    // 6.4: the power-up event of an NE whose boot phase ends at t, shifted by realism_6_4.powerup_lag_s (never before
    // the power returned: lag >= -boot_s)
    void TePowerUp(int ne, int64_t t)
    {
        const int64_t lag = te.on64 ? std::max<int64_t>(te.puLag, -std::llround(te.bootS)) : 0;
        if (lag > 0)
        {
            te.puPend.emplace_back(t + lag, ne);
            return;
        }
        Raise(ne, -1, 0, AK_POWER_FAIL, t + lag, true);
    }

    // 6.4 / 6.5: phase of an NE of an outage scenario at t: 0 dark, 1 battery hold (powered, under voltage),
    // 2 power back (dur_s ended the outage; the boot phase follows)
    int64_t TeHoldS(const Fault& f, int ne, int64_t w) const
    {
        // R-14 mains: one battery per site; R-7 / N-4: one power plant for the fault
        const uint64_t who = f.id == "P-14" ? static_cast<uint64_t>(T.ne[ne].id) + 1 : 0;
        const double u = TeU(HashSeed(cfg.seed, RK_TE_HOLD, static_cast<uint64_t>(f.idx), who));
        const double h = std::min(te.holdQ.At(u), te.holdMaxShare * static_cast<double>(w));
        return std::max<int64_t>(1, std::llround(h));
    }

    int TePhase(const Fault& f, int ne, int64_t t) const
    {
        int64_t end = f.t1;
        if (te.on64 && f.p.count("dur_s"))
        {
            end = std::min(f.t1, f.t0 + std::max<int64_t>(1, std::llround(f.D("dur_s"))));
        }
        if (t >= end)
        {
            return 2;
        }
        const bool hold = te.on65 && (f.id == "P-14" || (f.p.count("precursor") && f.S("precursor") == "true"));
        if (hold && t < f.t0 + TeHoldS(f, ne, std::min(end, simS) - f.t0))
        {
            return 1;
        }
        return 0;
    }

    void TeDark(const Fault& f, int ne, int64_t t, bool gasp)
    {
        const int ph = TePhase(f, ne, t);
        if (ph == 0)
        {
            ov.neOff[ne] = 1;
            ov.neGasp[ne] = gasp;
        }
        else if (ph == 1)
        {
            ov.neUV[ne] = 1; // battery hold: powered, under voltage
            if (t == f.t0)
            {
                ++te.nHold;
            }
        }
    }

    // 6.6: the unit comes back from a reboot (first second after an off phase): RFU reset (1721) at its NE
    void TeRfuReset(const Fault& f, int64_t t, int64_t cyc)
    {
        if (!te.on66 || t == f.t0 || ((t - f.t0) % cyc) != static_cast<int64_t>(C.rebootOffS) || ov.neOff[f.fromNe])
        {
            return;
        }
        for (int k = 0; k < T.lk[f.link].nCar; ++k)
        {
            if (f.car < 0 || f.car == k)
            {
                TeRaiseStr(f.fromNe, f.link, k + 1, "rfu_reset", t, true);
                ++te.nRfuReset;
            }
        }
    }

    // 6.7: Ethernet interface down at a Loss of Carrier raise, up at its clear (decided once per episode)
    void TeEthIf(int ev, int64_t t, bool down)
    {
        if (!te.on67 || ev < 0)
        {
            return;
        }
        const int ne = events[ev].ne, link = events[ev].link;
        const int64_t r0 = events[ev].raised;
        if (TeU(HashSeed(cfg.seed, RK_TE_ETHIF, static_cast<uint64_t>(T.ne[ne].id), static_cast<uint64_t>(link + 1),
                         static_cast<uint64_t>(r0))) >= te.ifShare)
        {
            return;
        }
        TeRaiseStr(ne, link, 0, down ? "eth_interface_down" : "eth_interface_up", t, true);
        ++te.nEthIf;
    }

    // 6.8: 1+1 switchover at both ends; each end 0..offset_max_s after the switch, inside the window
    void TeProtSwitch(const Fault& f, const Lk& L, int64_t t)
    {
        for (int e = 0; e < 2; ++e)
        {
            int64_t at = f.tSwitch;
            if (te.on68)
            {
                const double u = TeU(HashSeed(cfg.seed, RK_TE_PSW, static_cast<uint64_t>(f.idx), static_cast<uint64_t>(e)));
                at = std::min(at + static_cast<int64_t>(std::floor(u * (te.offMaxS + 1))), std::min(simS, f.t1) - 1);
            }
            if (t == at)
            {
                Raise(e == 0 ? L.a : L.b, f.link, 0, AK_PROT_SWITCH, t, true);
            }
        }
    }

    // routed path trees from every core over the links in routing now (identical at both fidelities)
    void TeRoutes(std::vector<std::vector<int>>& pl, std::vector<std::vector<int>>& pn) const
    {
        pl.assign(T.cores.size(), std::vector<int>(T.ne.size(), -1));
        pn.assign(T.cores.size(), std::vector<int>(T.ne.size(), -1));
        Route(pl, pn);
    }

    // 6.9 R-3: extra demand on the site's down core flow = max(rate x daily shape, 1.1 x path bottleneck)
    double TeR3Extra(Fault& f, int64_t t)
    {
        const double rate = f.D("rate_mbps");
        if (!te.on69)
        {
            return rate;
        }
        auto it = te.r3Cb.find(f.idx);
        if (it == te.r3Cb.end())
        {
            double cb = 1e18;
            const Ne& n = T.ne[f.ne];
            if (!n.isCore && n.core >= 0 && coreSlot[n.core] >= 0)
            {
                std::vector<std::vector<int>> pl, pn;
                TeRoutes(pl, pn);
                const int cs = coreSlot[n.core];
                for (int x = f.ne, g = 0; x != n.core && x >= 0 && g < 100000; ++g)
                {
                    const int l = pl[cs][x];
                    if (l < 0)
                    {
                        break;
                    }
                    if (T.lk[l].capMbps > 0)
                    {
                        cb = std::min(cb, T.lk[l].capMbps);
                    }
                    x = pn[cs][x];
                }
            }
            cb = cb >= 1e17 ? 0 : cb;
            it = te.r3Cb.emplace(f.idx, cb).first;
            f.notes.push_back("realism 6.9: extra demand follows the daily shape, >= " + Fmt(te.r3Floor, 2) +
                              " x path bottleneck " + Fmt(cb, 1) + " Mbit/s");
        }
        const int64_t e = Epoch(t);
        const double h = static_cast<double>(((e % 86400) + 86400) % 86400) / 3600.0;
        const int h0 = static_cast<int>(h) % 24;
        const double fr = h - std::floor(h);
        double mean = 0;
        for (double v : C.diurnalEth)
        {
            mean += v / 24.0;
        }
        const double env = (C.diurnalEth[h0] * (1 - fr) + C.diurnalEth[(h0 + 1) % 24] * fr) / std::max(1e-9, mean);
        return std::max(rate * env, te.r3Floor * it->second);
    }

    // 6.9 R-4: cap = min(rate_mbps, 0.5 x the lowest demand so far in the window of the core flows routed over the
    // hop direction at the first second); the demand is the model's (identical at both fidelities)
    double TeR4Cap(Fault& f, int64_t t)
    {
        const double rate = f.D("rate_mbps");
        if (!te.on69)
        {
            return rate;
        }
        auto it = te.r4Sites.find(f.idx);
        if (it == te.r4Sites.end())
        {
            std::vector<std::pair<int, bool>> v;
            std::vector<std::vector<int>> pl, pn;
            TeRoutes(pl, pn);
            for (size_t s = 0; s < T.ne.size(); ++s)
            {
                const Ne& n = T.ne[s];
                if (n.isCore || n.core < 0 || coreSlot[n.core] < 0)
                {
                    continue;
                }
                const int cs = coreSlot[n.core];
                for (int x = static_cast<int>(s), g = 0; x != n.core && x >= 0 && g < 100000; ++g)
                {
                    const int l = pl[cs][x], y = pn[cs][x];
                    if (l < 0 || y < 0)
                    {
                        break;
                    }
                    if (l == f.link)
                    {
                        if ((T.lk[l].a == y ? 0 : 1) == f.dirAB)
                        {
                            v.emplace_back(static_cast<int>(s), true); // down flow crosses y -> x
                        }
                        if ((T.lk[l].a == x ? 0 : 1) == f.dirAB)
                        {
                            v.emplace_back(static_cast<int>(s), false); // up flow crosses x -> y
                        }
                        break;
                    }
                    x = y;
                }
            }
            it = te.r4Sites.emplace(f.idx, v).first;
            f.notes.push_back("realism 6.9: cap = min(rate_mbps, " + Fmt(te.r4Share, 2) + " x lowest demand so far of " +
                              std::to_string(v.size()) + " core flows over the hop direction)");
        }
        double d = 0;
        for (const auto& sd : it->second)
        {
            d += Demand(sd.first, t, sd.second);
        }
        double& mn = te.r4Min.emplace(f.idx, 1e18).first->second;
        if (d > 0)
        {
            mn = std::min(mn, d);
        }
        return mn >= 1e17 ? rate : std::max(1e-3, std::min(rate, te.r4Share * mn));
    }
    // ==================================================================== [TE] end

    void ApplyBackground(int64_t t)
    {
        if (!cfg.background)
        {
            return;
        }
        for (size_t l = 0; l < ls.size(); ++l)
        {
            LinkSt& s = ls[l];
            s.bgFade = 0;
            for (const auto& e : s.fades)
            {
                if (e.start > t)
                {
                    break;
                }
                if (t < e.start + e.dur)
                {
                    double x = static_cast<double>(t - e.start) / static_cast<double>(e.dur);
                    s.bgFade += e.depth * std::pow(std::sin(kPi * x), 0.7);
                }
            }
        }
    }

    // ------------------------------------------------------------------ [TB] track TB: radio PM statistics
    // 2.2 in-bin scintillation, 2.6 MSE/XPI noise per population, 2.8 G.826 (BBE per ES second, SES sources,
    // 2.8u UAS versus depth), 3.3 counter/alarm thresholds split from the ACM ladder, MIN_PR/MIN_BT over locked
    // seconds, 3.4 threshold-counter population.  Everything is off under --legacy=1 (RealismOn) and per step with
    // --realismSkip.  New streams RK_TB_* (1200-1299) only, so no existing draw moves.
    bool tb22 = false, tb26 = false, tb28 = false, tb28u = false, tb33 = false, tb34 = false;
    int tbMteStuck = 0, tbRt1Stuck = 0, tbReqLinks = 0;
    double tbScPhi = 0, tbScInno = 1, tbScPhiF = 0, tbScInnoF = 1; // 2.2 AR(1) coefficients (clear-air, fade part)

    void TbInit()
    {
        tb22 = RealismOn("2.2");
        tb26 = RealismOn("2.6");
        tb28 = RealismOn("2.8");
        tb28u = RealismOn("2.8u") && cfg.background; // background SES runs: off with --background=0
        tb33 = RealismOn("3.3");
        tb34 = RealismOn("3.4");
        tbScPhi = std::exp(-1.0 / std::max(0.05, C.tbScintTau));
        tbScInno = std::sqrt(1 - tbScPhi * tbScPhi);
        tbScPhiF = std::exp(-1.0 / std::max(0.05, C.tbScintFadeTau));
        tbScInnoF = std::sqrt(1 - tbScPhiF * tbScPhiF);
        for (size_t i = 0; i < cd.size(); ++i)
        {
            CD& c = cd[i];
            const Lk& L = T.lk[c.link];
            uint64_t ia = static_cast<uint64_t>(T.ne[L.a].id), ib = static_cast<uint64_t>(T.ne[L.b].id);
            uint64_t ab = ia * 1000003ULL + ib, k = static_cast<uint64_t>(c.car), d = static_cast<uint64_t>(c.dir);
            c.rngTb = Rng(HashSeed(cfg.seed, RK_TB_SCINT, ab, k, d));
            c.rngTbUas = Rng(HashSeed(cfg.seed, RK_TB_UAS, ab, k, d));
            if (tb22)
            {
                // per-link clear-air level (path property: shared by both directions and every carrier), lognormal
                // with mean 1
                Rng rl(HashSeed(cfg.seed, RK_TB_SCINT_LINK, ab));
                double sd = C.tbScintLinkLogSd;
                c.tbScSig = C.tbScintSigma * std::exp(sd * rl.Normal() - 0.5 * sd * sd);
                c.tbSc = c.rngTb.Normal(); // stationary start (unit variance)
                c.tbScF = c.rngTb.Normal();
            }
            if (tb26)
            {
                Rng rn(HashSeed(cfg.seed, RK_TB_NOISE_LINK, ab, k, d));
                double n1 = rn.Normal(), n2 = rn.Normal();
                c.tbMseMul = std::exp(C.tbMseLinkLogSd * n1 - 0.5 * C.tbMseLinkLogSd * C.tbMseLinkLogSd);
                c.tbXpiMul = std::exp(C.tbXpiLinkLogSd * n2 - 0.5 * C.tbXpiLinkLogSd * C.tbXpiLinkLogSd);
                c.mn *= c.tbMseMul;
            }
            // 3.3: the "Radio signal degrade" alarm keeps c.mseThr exactly as set when the carrier-direction was built
            // (from the ladder before any per-width requirement below), so its pop-ups do not move; the MSE_TH_EXC
            // counter gets its own threshold: one measured level for every link (real stuck series sit above it by
            // level, MSE_MAX p50 -30 dB vs -39 dB for the others)
            c.tbMseThrPm = tb33 ? C.tbMseThExcDb : c.mseThr;
            c.tbMseThrPmN = c.tbMseThrPm; // [fix] the normal thresholds (D5: shown on l5 inside the window)
            c.tbT1pmN = c.t1pm;
            c.tbLastProf = c.prof;
            c.tbLastBr = L.ladder.empty() ? 0.0 : L.ladder[std::max(0, std::min(c.prof, static_cast<int>(L.ladder.size()) - 1))];
            if (tb34 && L.isRadio && cfg.background) // a background layer (D5): off with --background=0
            {
                Rng rs(HashSeed(cfg.seed, RK_TB_STUCK, ab, k, d));
                double u1 = rs.U(), u2 = rs.U();
                // a carrier-end whose MSE already sits above the counter threshold is stuck by level; the extra
                // share models ends whose configured threshold sits inside the normal range
                if (u1 < C.tbMteStuckShare)
                {
                    c.tbMseThrPm = -99.0;
                    c.tbStuckM = true;
                    ++tbMteStuck;
                    TbTruthStuck(c, L, "mse_th_exc");
                }
                if (u2 < C.tbRt1StuckShare)
                {
                    c.t1pm = 99.0;
                    c.tbStuckR = true;
                    ++tbRt1Stuck;
                    TbTruthStuck(c, L, "rsl_t1");
                }
            }
        }
        // 3.3: per-width MSE requirements of the ACM ladder (calibration realism_3_3.mse_req_db_by_bandwidth_mhz or
        // mse_req_db in acm.profiles_by_bandwidth_mhz); applied after the alarm thresholds were taken above
        if (tb33 && !C.tbMseReqByBw.empty())
        {
            for (auto& L : T.lk)
            {
                if (!L.isRadio || L.mseReq.empty())
                {
                    continue;
                }
                for (int p = 0; p < static_cast<int>(L.mseReq.size()); ++p)
                {
                    L.mseReq[p] = C.TbMseReq(L.bwMhz, p, L.mseReq[p]);
                    if (p > 0)
                    {
                        L.mseReq[p] = std::min(L.mseReq[p], L.mseReq[p - 1]); // a higher profile never needs worse MSE
                    }
                }
                ++tbReqLinks;
            }
        }
    }

    // 3.4: a stuck counter is a labelled background layer (D5): one truth row per carrier-end, whole run
    void TbTruthStuck(const CD& c, const Lk& L, const char* counter)
    {
        std::ostringstream os;
        os << "{\"id\":\"BG\",\"kind\":\"stuck_counter\",\"target\":\"" << L.id << "\",\"t0\":0,\"t1\":" << simS
           << ",\"params\":{\"counter\":\"" << counter << "\",\"carrier\":" << (c.car + 1) << ",\"end\":\""
           << (c.dir == 1 ? 'A' : 'Z') << "\"},\"affected_ne_ids\":[" << T.ne[c.rxNe].id << "],\"affected_link_ids\":[\""
           << L.id << "\"],\"root_ne_ids\":[],\"root_link_ids\":[]}";
        truthBg.push_back(os.str());
    }

    // 3.3: MIN_PR / MAX_PR / MIN_BT / MAX_BT over the seconds with locked frames (real profile-changed bins have
    // MIN_BT 0 in 0-0.3 %; a LOF second used to put profile 0 / bitrate 0 into the bin).  Returns true when the
    // caller should accumulate this second; a LOF second only records the profile held before the loss.
    bool TbProfSec(CD& c, RadioAcc& A, bool lof)
    {
        if (lof)
        {
            A.tbHoldProf = c.tbLastProf;
            A.tbHoldBr = c.tbLastBr;
            return false;
        }
        c.tbLastProf = c.prof;
        c.tbLastBr = c.br;
        return true;
    }

    // 3.3: a bin without any locked second reports the held profile / bitrate (never 0 from the LOF itself)
    void TbFixBin(int slot)
    {
        for (auto& c : cd)
        {
            RadioAcc& A = c.acc[slot];
            if (A.anyRx && A.profMax < 0 && A.tbHoldProf >= 0)
            {
                A.profMin = A.profMax = A.tbHoldProf;
                A.brMin = A.brMax = A.tbHoldBr;
            }
        }
    }

    // 2.2: scintillation (dB, added to the attenuation) of carrier-direction i this second: a fast clear-air part
    // (per-link level) plus a slower part scaled by the background fade depth (s.bgFade only, never fault
    // attenuation).  Two Normals per second are always drawn (common random numbers); none is applied on a
    // carrier-direction under a scripted RF overlay, so scripted fault attenuation and its first raises keep their second.
    double TbScint(CD& c, const LinkSt& s, size_t i)
    {
        c.tbSc = tbScPhi * c.tbSc + tbScInno * c.rngTb.Normal();
        c.tbScF = tbScPhiF * c.tbScF + tbScInnoF * c.rngTb.Normal();
        // [fix] the P-29 storm (cdMseRiseSil) is no scripted RF overlay here: scintillation stays as in the twin
        if (ov.cdAtt[i] != 0 || (ov.cdMseRise[i] - ov.cdMseRiseSil[i]) != 0)
        {
            return 0.0;
        }
        return c.tbSc * c.tbScSig + c.tbScF * C.tbScintPerDb * std::max(0.0, s.bgFade);
    }

    // 2.8u: extra G.826 SES runs (>= 10 s, so they enter UAS) at moderate background depth, from the calibration's
    // g826.uas_given_depth; alarm-neutral (no LOF).  One U per second is always drawn.  Returns true in a run second.
    // dBg: background attenuation below clear air (fade + wander + scintillation; no chronic offset, no fault);
    // marginBg: background depth at which this carrier-direction loses frames
    bool TbUasRun(CD& c, size_t i, double dBg, double marginBg, bool lof)
    {
        double u = c.rngTbUas.U();
        // [fix] the alarm-silent faults' overlays (P-5 / P-29) do not stop a background run (as in the twin)
        if (lof || ov.cdAtt[i] != 0 || (ov.cdMseRise[i] - ov.cdMseRiseSil[i]) != 0 || ov.cdEsShareNS[i] != 0)
        {
            c.tbUasLeft = 0; // a run never overlaps a LOF or a scripted fault on this carrier-direction
            return false;
        }
        if (c.tbUasLeft > 0)
        {
            --c.tbUasLeft;
            return true;
        }
        const double depth = dBg;
        if (depth < 3.0 || depth > marginBg - C.tbUasMaxDepthBelowMarginDb)
        {
            return false;
        }
        double P = std::min(0.999, std::max(0.0, C.tbUasGivenDepth.At(depth)));
        double h = -std::log(1 - P) / 900.0 * C.tbUasScale;
        if (u < h)
        {
            // run length 10 s + Exp(mean): the uniform's position below h is a second uniform (no extra draw)
            double v = std::max(1e-12, u / h);
            c.tbUasLeft = 10 + static_cast<int>(-std::log(v) * C.tbUasRunMeanS) - 1;
            return true;
        }
        return false;
    }

    // ============================================================================================================
    // [TG] realism v2 track TG.
    //  6.1  routing adjacency state machine: a hop whose radio (or an end NE) fails stays in routing for a dead
    //       interval drawn per outage (traffic over it is black-holed), then leaves routing; the dead count only
    //       resets when a hello gets through, U{1..hello_s} s after the radio is back (so a flap train with short gaps
    //       counts as one outage); once the radio is back it re-enters only after a hold drawn per outage.
    //       Interface-down causes (wired links, port failure, C1) keep the immediate drop and the route_hold_s clean
    //       hold.  Reach / LOST CONTACT, VPN paths and the original-code ospf_neighbor_down follow routeUp, so they
    //       follow the adjacency.  Off under --realismSkip=6.1.
    //  2.3  background short link flaps (only with 6.1 and --background=1; routing.flaps.*): trains of short LOFs
    //       (rows <= 60 s; longer LOFs come from the fade model) per link end, either a propagation dip (both
    //       directions, every carrier) or a one-ended non-RF LOF on one carrier-direction; never on a fault's links
    //       inside its window (+300 s).  Each train is a BG entry in truth.json (kind flap_dip / flap_nonrf).
    //  C1   P-26 L3 adjacency loss with the radio up: the hop leaves routing dead_s after t0 (radio PM and radio
    //       alarms unchanged, no Loss of Carrier); back route_hold_s after t1.
    //  C2   P-27 VPN service loss at an aggregation PE: the VPNs whose path runs through the PE (`share` of them) are
    //       black-holed at the PE from t0 and withdrawn at their source after detect_s (low fidelity; high fidelity
    //       stops them at the source from t0: only Ethernet counters differ).  Transport, routing, management untouched.
    //  6.11 --vpnPolicy=hub: each spoke's VPN goes to its aggregation hub (first father with radio degree >= 3).
    struct TgAdj
    {
        int run = 0;       // seconds since the last hello got through while the adjacency is up (dead-interval count)
        int up = 0;        // seconds the radio has been back while the dead count still runs (no hello yet)
        int dead = 1;      // dead interval of the current outage (s)
        int hold = 10;     // clean seconds before the adjacency is back (drawn with the dead interval)
        int helloWait = 1; // seconds from the radio's return to the next hello (resets the dead count)
    };
    struct TgFlap
    {
        int64_t t0 = 0, t1 = 0; // LOF seconds [t0, t1)
        int link = -1, cdi = -1; // cdi >= 0: non-RF, that carrier-direction only; -1: dip on every carrier-direction
    };
    bool tgAdjOn = false, tgFlapOn = false, tgHubPolicy = false;
    Quant tgDeadQ, tgHoldQ, tgFlapDurQ, tgTrainsEndDayQ, tgTrainRowsQ, tgGapQ;
    double tgDipShare = 0.41, tgDipBelowDb = 3;
    int tgHelloS = 10;
    std::vector<TgAdj> tgAdj;
    std::vector<TgFlap> tgFlaps; // sorted by t0
    size_t tgFlapNext = 0;
    std::vector<size_t> tgFlapAct; // active flap indices
    std::vector<double> tgFlapAtt; // per carrier-direction, this second (dB)
    std::vector<char> tgFlapLof, tgL3Down;
    std::vector<std::vector<char>> tgVpnSel; // per fault index (P-27): selected VPNs
    std::vector<char> tgVpnHole, tgVpnCut;  // this second: VPN black-holed at its PE / withdrawn at its source
    std::vector<int> tgVpnPe;               // this second: PE node of the black-hole
    long tgAdjDown = 0, tgAdjMasked = 0, tgDeadHoleS = 0, tgTrains = 0, tgFlapsDip = 0, tgFlapsNonRf = 0, tgHubVpns = 0;

    uint64_t TgLinkKey(int l) const
    {
        return static_cast<uint64_t>(T.ne[T.lk[l].a].id) * 1000003ULL + static_cast<uint64_t>(T.ne[T.lk[l].b].id);
    }

    void TgInit()
    {
        tgL3Down.assign(T.lk.size(), 0);
        TgCheckFaults();
        if (cfg.legacy)
        {
            return;
        }
        tgAdjOn = RealismOn("6.1");
        if (tgAdjOn)
        {
            tgDeadQ = C.Q("routing.adjacency.dead_s_q", Quant::From({{0.0, 1}, {0.10, 5}, {0.50, 42}, {0.90, 131}, {1.0, 180}}),
                          "[DATA] Network E: OSPF neighbour down after a radio link break, onset p10 3-8, p50 38-46, "
                          "p90 130-133 s; p0 [INF] 1 s, p100 [ASM] 180 s");
            tgHoldQ = C.Q("routing.adjacency.hold_s_q", Quant::From({{0.0, 10}, {0.10, 20}, {0.50, 119}, {0.90, 707}, {1.0, 900}}),
                          "[DATA] Network E: OSPF back after the radio episode ends, p50 119, p90 707 s; "
                          "p0 = model.route_hold_s, p10 [INF] 20 s (real p10 < 0 inside flap trains), p100 [ASM] 900 s");
            tgHelloS = std::max(1, static_cast<int>(std::lround(
                                       C.Num("routing.adjacency.hello_s", 10,
                                             "[INF] RFC 2328 HelloInterval default (dead p50 38-46 s = 4 x 10 s): after a break "
                                             "the dead count runs on until the next hello, U{1..hello_s} s after the radio is back"))));
            tgAdj.assign(T.lk.size(), TgAdj());
        }
        tgFlapOn = tgAdjOn && cfg.background && RealismOn("2.3");
        if (tgFlapOn)
        {
            TgInitFlaps();
        }
        bool anyC2 = false;
        for (const auto& f : faults)
        {
            anyC2 = anyC2 || f.id == "P-27";
        }
        if (anyC2)
        {
            tgVpnSel.assign(faults.size(), std::vector<char>());
            tgVpnHole.assign(vpns.size(), 0);
            tgVpnCut.assign(vpns.size(), 0);
            tgVpnPe.assign(vpns.size(), -1);
        }
    }

    void TgCheckFaults()
    {
        for (const auto& f : faults)
        {
            if (f.id != "P-26" && f.id != "P-27")
            {
                continue;
            }
            const char* step = f.id == "P-26" ? "C1" : "C2";
            if (cfg.legacy)
            {
                Die("fault '" + f.spec + "': " + f.id + " is not in the legacy profile (--legacy=1)");
            }
            const bool stepOn = f.id == "P-26" ? RealismOn("C1") : RealismOn("C2"); // [INT] literal ids
            if (!stepOn)
            {
                Die("fault '" + f.spec + "': " + f.id + " needs realism step " + step + " (it is in --realismSkip)");
            }
            if (f.id == "P-26" && !T.lk[f.link].isRadio)
            {
                Die("fault '" + f.spec + "': P-26 needs a radio hop (a wired port failure is P-19)");
            }
            if (f.id == "P-26" && f.D("dead_s") < 0)
            {
                Die("fault '" + f.spec + "': dead_s must be >= 0");
            }
            if (f.id == "P-27" && (f.D("share") <= 0 || f.D("share") > 1 || f.D("detect_s") < 0))
            {
                Die("fault '" + f.spec + "': P-27 needs 0 < share <= 1 and detect_s >= 0");
            }
            if (f.id == "P-27" && vpns.empty())
            {
                Die("fault '" + f.spec + "': P-27 needs VPN flows (--vpnShare > 0 and at least two spokes)");
            }
        }
    }

    void TgFootprint(Fault& f)
    {
        if (f.id == "P-26")
        {
            f.rootLink.insert(f.link);
            AddLinkDown(f, f.link, true); // both ends + the management subtree below a tree hop
            f.notes.push_back("C1: routing adjacency (L3 control plane of both end NEs) lost dead_s after t0; radio up");
        }
        else
        {
            f.rootNe.insert(f.ne);
            f.affNe.insert(f.ne);
            for (int l : T.ne[f.ne].links)
            {
                f.affLink.insert(l);
            }
            f.notes.push_back("C2: VPN service plane (BGP/VRF) of the PE lost; its VPNs black-holed, withdrawn after detect_s");
        }
    }

    void TgApplyFault(Fault& f, int64_t t)
    {
        if (f.id == "P-26")
        {
            if (t - f.t0 >= static_cast<int64_t>(std::llround(f.D("dead_s"))))
            {
                tgL3Down[f.link] = 1;
            }
            return;
        }
        if (vpns.empty() || tgVpnSel.empty())
        {
            return;
        }
        std::vector<char>& sel = tgVpnSel[f.idx];
        if (sel.empty())
        {
            // first active second: the VPNs whose current path runs through the PE, `share` of them (hash per VPN)
            sel.assign(vpns.size(), 0);
            for (size_t v = 0; v < vpns.size(); ++v)
            {
                std::vector<int> p = VpnPath(v);
                if (std::find(p.begin(), p.end(), f.ne) == p.end())
                {
                    continue;
                }
                const uint64_t h = HashSeed(cfg.seed, RK_TG_VPN, static_cast<uint64_t>(f.idx), static_cast<uint64_t>(vpns[v].id));
                if (static_cast<double>(h >> 11) * (1.0 / 9007199254740992.0) >= f.D("share"))
                {
                    continue;
                }
                sel[v] = 1;
                f.affNe.insert(vpns[v].src);
                f.affNe.insert(vpns[v].dst);
            }
        }
        const bool withdrawn = t - f.t0 >= static_cast<int64_t>(std::llround(f.D("detect_s")));
        for (size_t v = 0; v < vpns.size(); ++v)
        {
            if (!sel[v])
            {
                continue;
            }
            std::vector<int> p = VpnPath(v);
            if (std::find(p.begin(), p.end(), f.ne) == p.end())
            {
                continue; // rerouted around the PE by another event: not anchored at it any more
            }
            if (withdrawn)
            {
                tgVpnCut[v] = 1;
            }
            else
            {
                tgVpnHole[v] = 1;
                tgVpnPe[v] = f.ne;
            }
        }
    }

    // low fidelity: VPN v is dropped at `node` this second (black-hole at its PE)
    bool TgVpnHoleAt(size_t v, int node) const
    {
        return v < tgVpnHole.size() && tgVpnHole[v] && tgVpnPe[v] == node;
    }

    // VPN v is not sent this second (withdrawn; at high fidelity also while black-holed)
    bool TgVpnCutAt(size_t v, bool high) const
    {
        return v < tgVpnCut.size() && (tgVpnCut[v] || (high && tgVpnHole[v]));
    }

    // every second, before the faults: reset the per-second TG overlays and apply the active flaps
    void TgPreStep(int64_t t)
    {
        if (!tgL3Down.empty())
        {
            std::fill(tgL3Down.begin(), tgL3Down.end(), 0);
        }
        if (!tgVpnHole.empty())
        {
            std::fill(tgVpnHole.begin(), tgVpnHole.end(), 0);
            std::fill(tgVpnCut.begin(), tgVpnCut.end(), 0);
        }
        if (!tgFlapOn)
        {
            return;
        }
        std::fill(tgFlapAtt.begin(), tgFlapAtt.end(), 0.0);
        std::fill(tgFlapLof.begin(), tgFlapLof.end(), 0);
        while (tgFlapNext < tgFlaps.size() && tgFlaps[tgFlapNext].t0 <= t)
        {
            tgFlapAct.push_back(tgFlapNext++);
        }
        size_t w = 0;
        for (size_t idx : tgFlapAct)
        {
            const TgFlap& x = tgFlaps[idx];
            if (t >= x.t1)
            {
                continue;
            }
            tgFlapAct[w++] = idx;
            if (x.cdi >= 0)
            {
                tgFlapLof[x.cdi] = 1;
                continue;
            }
            const Lk& L = T.lk[x.link];
            for (int k = 0; k < L.nCar; ++k)
            {
                for (int d = 0; d < 2; ++d)
                {
                    const int i = CdIndex(x.link, k, d);
                    // the received level sits tgDipBelowDb below the LOF threshold (an RF dip crossing it)
                    tgFlapAtt[i] = std::max(tgFlapAtt[i], cd[i].nominal - cd[i].thr + tgDipBelowDb);
                }
            }
        }
        tgFlapAct.resize(w);
    }

    void TgInitFlaps()
    {
        // [DATA] Network A: short "Radio loss of frame" rows (clear within 60 s of the raise) and their trains.  Flaps model
        // the short rows only; longer LOFs come from the fade model.
        tgTrainsEndDayQ = C.Q("routing.flaps.trains_per_end_day_q",
                              Quant::From({{0.0, 0.0}, {0.80, 0.0}, {0.85, 0.1429}, {0.90, 0.2857}, {0.925, 0.5714}, {0.95, 1.1429},
                                           {0.975, 4.571}, {0.99, 18.52}, {0.995, 76.57}, {1.0, 137.8}}),
                              "[DATA] Network A: short-LOF trains per link end and day (mean 1.065); p100 [INF] 137.8 so that the mean of the quantile function is 1.065; [INF] "
                              "drawn once per link for both ends");
        tgTrainRowsQ = C.Q("routing.flaps.rows_per_train_q",
                           Quant::From({{0.0, 1}, {0.50, 1}, {0.55, 1}, {0.60, 2}, {0.70, 2}, {0.75, 3}, {0.80, 3}, {0.85, 4},
                                        {0.90, 6}, {0.95, 10}, {0.975, 12}, {0.99, 17}, {0.995, 21}, {1.0, 73}}),
                           "[DATA] Network A: short LOF rows per train (raise-to-raise <= 60 s on one interface), mean 2.67");
        tgFlapDurQ = C.Q("routing.flaps.row_s_q",
                         Quant::From({{0.0, 0.0}, {0.10, 0.5}, {0.25, 1.0}, {0.50, 2.5}, {0.75, 14.5}, {0.90, 26}, {0.95, 31},
                                      {0.99, 43.5}, {1.0, 60}}),
                         "[DATA] Network A: short LOF row duration, mid of the native-log bracket; LOF seconds = row "
                         "duration - (model.lof_clear_s - 1), at least 1 [INF] (rows shorter than lof_clear_s cannot be produced)");
        tgGapQ = C.Q("routing.flaps.gap_s_q", Quant::From({{0.0, 0.0}, {0.10, 2}, {0.25, 5}, {0.50, 16}, {0.75, 32}, {0.90, 46}, {1.0, 60}}),
                     "[DATA] Network A: raise-to-raise gap inside a train (the next raise waits for the clear)");
        const double far = std::min(0.99, std::max(0.0, C.Num("routing.flaps.far_end_share", 0.58,
                                                              "[DATA] Network A: short trains with a far-end LOF "
                                                              "within 60 s (0.58)")));
        // a dip is seen at both ends and counted there twice: dip share of the drawn events = (far/2)/(1 - far/2)
        tgDipShare = (far / 2) / (1 - far / 2);
        tgDipBelowDb = C.Num("routing.flaps.dip_below_thr_db", 3, "[ASM] a dip takes the received level 3 dB below the LOF threshold");
        const int64_t lofClr = std::max<int64_t>(1, static_cast<int64_t>(C.lofClearS));
        tgFlapAtt.assign(cd.size(), 0.0);
        tgFlapLof.assign(cd.size(), 0);
        // never on a fault's links inside its window (+300 s)
        // [INT fix of TG] nor in a margin before t0: a flap train that ends just before t0 can keep
        // the hop out of routing for up to dead max + hold max, which would hide the fault's own lost_contact /
        // ospf_neighbor_down pop-up (the earlier row is also in the no-fault twin); margin = dead p100 + hold p100
        // + 60 s with 6.1 on (1,140 s with the default quantiles), else 300 s
        const int64_t preS = tgAdjOn ? static_cast<int64_t>(std::ceil(tgDeadQ.At(1.0) + tgHoldQ.At(1.0) + 60.0)) : 300;
        std::vector<std::vector<std::pair<int64_t, int64_t>>> busy(T.lk.size());
        // [fix] D5 signature hops only (was: every affected link; C2 blocked flaps on all hops of the PE and
        // R-3 / R-9 / R-10 on hops they never touch at the radio layer)
        for (size_t i = 0; i < faults.size() && i < d5.size(); ++i)
        {
            const Fault& f = faults[i];
            if (d5[i].silent)
            {
                continue; // [fix] alarm-silent fault: no D5 window, the hop's flaps run as in the twin
            }
            for (int l : d5[i].l5)
            {
                busy[l].push_back({f.t0 - preS, f.t1 + 300});
            }
        }
        auto isBusy = [&](int l, int64_t a, int64_t b) {
            for (const auto& w : busy[l])
            {
                if (a < w.second && b > w.first)
                {
                    return true;
                }
            }
            return false;
        };
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            const Lk& L = T.lk[l];
            if (!L.isRadio)
            {
                continue;
            }
            // one flap propensity per link, shared by its two ends: flappy ends come in pairs (real short trains have
            // a far-end LOF within 60 s in 58 % of cases; per-end draws gave 30 % of ends with rows in a week, real 17 %)
            Rng rl(HashSeed(cfg.seed, RK_TG_FLAP, TgLinkKey(static_cast<int>(l)), 2, 1));
            const double trainsDay = std::max(0.0, tgTrainsEndDayQ.At(rl.U()));
            for (int d = 0; d < 2; ++d) // d: receive direction of the end that flaps (0: received at b)
            {
                Rng r(HashSeed(cfg.seed, RK_TG_FLAP, TgLinkKey(static_cast<int>(l)), static_cast<uint64_t>(d), 1));
                // trains seen at this end per drawn event: one carrier-direction (non-RF) or every carrier at both ends (dip,
                // the far end's dips land here too); one train per carrier interface as in the data
                const double perEvt = (1 - tgDipShare) + 2 * tgDipShare * L.nCar;
                const int n = r.Poisson(trainsDay / perEvt * static_cast<double>(simS) / 86400.0);
                for (int j = 0; j < n; ++j)
                {
                    const bool dip = r.U() < tgDipShare;
                    const int k = std::min(L.nCar - 1, static_cast<int>(r.U() * L.nCar));
                    const int m = std::max(1, static_cast<int>(std::lround(tgTrainRowsQ.At(r.U()))));
                    int64_t t = static_cast<int64_t>(r.U() * static_cast<double>(simS));
                    std::vector<TgFlap> train;
                    for (int q = 0; q < m && t < simS; ++q)
                    {
                        TgFlap x;
                        x.link = static_cast<int>(l);
                        x.cdi = dip ? -1 : CdIndex(static_cast<int>(l), k, d);
                        x.t0 = t;
                        const int64_t lofS = std::max<int64_t>(1, std::llround(tgFlapDurQ.At(r.U())) - (lofClr - 1));
                        x.t1 = std::min<int64_t>(simS, t + lofS);
                        train.push_back(x);
                        t += std::max<int64_t>(std::llround(tgGapQ.At(r.U())), lofS + lofClr); // next raise after the clear
                    }
                    // [fix] start rule per flap: the flaps that would start inside a D5 window of the hop are
                    // dropped, the rest of the train runs as in the twin (was: the whole train when it overlapped)
                    {
                        size_t w = 0;
                        for (size_t q = 0; q < train.size(); ++q)
                        {
                            if (!isBusy(static_cast<int>(l), train[q].t0, train[q].t0 + 1))
                            {
                                train[w++] = train[q];
                            }
                        }
                        train.resize(w);
                    }
                    if (train.empty())
                    {
                        continue;
                    }
                    ++tgTrains;
                    (dip ? tgFlapsDip : tgFlapsNonRf) += static_cast<long>(train.size());
                    tgFlaps.insert(tgFlaps.end(), train.begin(), train.end());
                    const int endNe = d == 0 ? L.b : L.a;
                    std::ostringstream os;
                    os << "{\"id\":\"BG\",\"kind\":\"" << (dip ? "flap_dip" : "flap_nonrf") << "\",\"target\":\"" << L.id
                       << "\",\"t0\":" << train.front().t0 << ",\"t1\":" << train.back().t1 << ",\"params\":{\"flaps\":" << train.size()
                       << ",\"end_ne\":" << T.ne[endNe].id << (dip ? "" : ",\"carrier\":" + std::to_string(k + 1))
                       << "},\"affected_ne_ids\":[" << T.ne[L.a].id << "," << T.ne[L.b].id << "],\"affected_link_ids\":[\"" << L.id
                       << "\"],\"root_ne_ids\":[],\"root_link_ids\":[\"" << L.id << "\"],\"step\":\"2.3\"}";
                    truthBg.push_back(os.str());
                }
            }
        }
        std::stable_sort(tgFlaps.begin(), tgFlaps.end(), [](const TgFlap& x, const TgFlap& y) { return x.t0 < y.t0; });
    }

    // 6.1: one second of the adjacency state machine of link l (t > 0)
    void TgAdjStep(int l, bool raw, int64_t t)
    {
        LinkSt& s = ls[l];
        TgAdj& a = tgAdj[l];
        // interface down (wired link, port failure, C1 after its dead_s): out at once, back after the clean hold
        const bool hard = !T.lk[l].isRadio || ov.lkWiredDown[l] || (ov.lkRouteDown[l] && ov.lkPortSide[l]) || tgL3Down[l];
        if (s.routeUp)
        {
            if (raw)
            {
                if (a.run == 0)
                {
                    return;
                }
                // radio back, adjacency still up: the dead count runs on until the next hello gets through
                if (++a.up >= a.helloWait)
                {
                    ++tgAdjMasked; // outage shorter than its dead interval: the adjacency never dropped
                    a.run = 0;
                    a.up = 0;
                    return;
                }
                if (++a.run < a.dead)
                {
                    return;
                }
                a.hold = std::max(a.hold, static_cast<int>(C.routeHoldS)); // dead interval expired before a hello
            }
            else if (!hard)
            {
                if (a.run == 0)
                {
                    Rng r(HashSeed(cfg.seed, RK_TG_ADJ, TgLinkKey(l), static_cast<uint64_t>(t)));
                    a.dead = std::max(1, static_cast<int>(std::lround(tgDeadQ.At(r.U()))));
                    a.hold = std::max(static_cast<int>(C.routeHoldS), static_cast<int>(std::lround(tgHoldQ.At(r.U()))));
                    a.helloWait = 1 + std::min(tgHelloS - 1, static_cast<int>(r.U() * tgHelloS)); // next hello: U{1..hello_s}
                }
                a.up = 0;
                ++tgDeadHoleS;
                if (++a.run < a.dead)
                {
                    return; // still in routing: traffic over the hop is black-holed
                }
            }
            else
            {
                a.hold = static_cast<int>(C.routeHoldS); // interface down: immediate, re-forms after the clean hold
            }
            s.routeUp = false;
            s.cleanRun = 0;
            routeDirty = true;
            a.run = 0;
            ++tgAdjDown;
            return;
        }
        if (raw)
        {
            if (++s.cleanRun >= a.hold)
            {
                s.routeUp = true;
                routeDirty = true;
            }
        }
        else
        {
            s.cleanRun = 0;
        }
    }

    // 6.11: the aggregation hub of spoke x (first node on its management father chain with >= 3 links), -1 if none
    int TgHubOf(int x, int& hops) const
    {
        hops = 0;
        for (int y = T.ne[x].father; y >= 0; y = T.ne[y].father)
        {
            ++hops;
            if (T.ne[y].isCore)
            {
                return -1; // reached the core: no aggregation hub on the way (spoke-to-core is the core flow)
            }
            if (T.ne[y].links.size() >= 3)
            {
                return y;
            }
            if (hops > static_cast<int>(T.ne.size()))
            {
                break;
            }
        }
        return -1;
    }

    std::string TgManifest() const
    {
        std::ostringstream os;
        os << ",\"tg\":{\"adjacency_6_1\":{\"on\":" << (tgAdjOn ? "true" : "false") << ",\"downs\":" << tgAdjDown
           << ",\"masked_outages\":" << tgAdjMasked << ",\"dead_interval_s\":" << tgDeadHoleS << "},\"flaps_2_3\":{\"on\":"
           << (tgFlapOn ? "true" : "false") << ",\"trains\":" << tgTrains << ",\"flaps_dip\":" << tgFlapsDip
           << ",\"flaps_nonrf\":" << tgFlapsNonRf << "},\"vpn_policy_6_11\":\"" << (tgHubPolicy ? "hub" : "leaf")
           << "\",\"hub_vpns\":" << tgHubVpns << "}";
        return os.str();
    }

    std::string TgTruthExtra(const Fault& F) const
    {
        if (F.id == "P-26")
        {
            return ",\"component\":\"l3_adjacency\",\"step\":\"C1\"";
        }
        if (F.id != "P-27")
        {
            return "";
        }
        std::ostringstream os;
        os << ",\"component\":\"vpn_service\",\"step\":\"C2\",\"vpn_ids\":[";
        bool first = true;
        if (static_cast<size_t>(F.idx) < tgVpnSel.size())
        {
            const auto& sel = tgVpnSel[F.idx];
            for (size_t v = 0; v < sel.size(); ++v)
            {
                if (sel[v])
                {
                    os << (first ? "" : ",") << vpns[v].id;
                    first = false;
                }
            }
        }
        os << "]";
        return os.str();
    }
    // ========================================================================================================== [TG]

    void Run(); // defined below
    void FinalTick();
    void Step(int64_t t);
    void StepRF(int64_t t, int slot);
    void StepLinks(int64_t t);
    // [TA] track TA (radio structure): state and functions, see the [TA] block after Engine::StepRF
    TaState ta;
    void TaInit();
    void TaStepLinks(int64_t t);
    double TaAtt(size_t i, const CD& c, const LinkSt& s, double n1);
    int TaRcfRaiseS(int l, int side, bool noFrames, int64_t t);
    void StepReach(int64_t t);
    void StepNeAlarms(int64_t t);
    void StepTrafficLow(int64_t t);
    void BuildFlows(int64_t t);
    void MakeFlows(int64_t t, const std::vector<std::vector<int>>& pLink, const std::vector<std::vector<int>>& pNe,
                   std::vector<FlowRec>& out, double* offered);
    void Recompute();
    void Route(std::vector<std::vector<int>>& pLink, std::vector<std::vector<int>>& pNe) const;
    void RouteFrom(const std::vector<int>& srcs, std::vector<std::vector<int>>& pLink,
                   std::vector<std::vector<int>>& pNe, int skipLink = -1) const; // [fix] skipLink: D5 failover
    void SelectVpns();
    void RouteVpns(int64_t t);
    void BuildVpnFlows(int64_t t);
    void MakeVpnFlows(int64_t t, std::vector<FlowRec>& out, double* offered);
    double VpnDemand(size_t v, bool fwd, int64_t t);
    std::vector<int> VpnPath(size_t v) const;
    void OrigOpen();
    void OrigStep(int64_t t, bool routeChanged);
    void AccumulateEth(int64_t t, int slot);
    double EthWindow(int ld, double raw, double cap);
    void StartBin(int bin);
    void WriteBin(int bin);
    void Finish();
    void WriteStatic();
    void WriteTruth();
    void WriteManifest(double wallS);
    double Demand(int site, int64_t t, bool down);      // core-flow demand (total x coreShare)
    double DemandTotal(int site, int64_t t, bool down); // all traffic of the site
};

// ------------------------------------------------------------------------------------------
// max-min fair allocation with demand caps (progressive bottleneck filling)
// ------------------------------------------------------------------------------------------
static void MaxMin(std::vector<FlowRec>& F, const std::vector<double>& cap)
{
    const size_t nl = cap.size();
    static std::vector<double> rem, load, lam;
    static std::vector<std::vector<int>> onLd;
    static std::vector<double> buf;
    rem = cap;
    load.assign(nl, 0);
    lam.assign(nl, 0);
    onLd.resize(nl);
    for (auto& v : onLd)
    {
        v.clear();
    }
    std::vector<char> act(F.size(), 0);
    size_t nAct = 0;
    for (size_t i = 0; i < F.size(); ++i)
    {
        F[i].alloc = 0;
        if (F[i].demand <= 0)
        {
            continue;
        }
        if (F[i].hops.empty())
        {
            F[i].alloc = F[i].demand;
            continue;
        }
        act[i] = 1;
        ++nAct;
        for (int ld : F[i].hops)
        {
            onLd[ld].push_back(static_cast<int>(i));
            load[ld] += F[i].demand;
        }
    }
    bool over = false;
    for (size_t ld = 0; ld < nl; ++ld)
    {
        if (load[ld] > rem[ld] * (1 + 1e-12))
        {
            over = true;
            break;
        }
    }
    if (!over)
    {
        for (size_t i = 0; i < F.size(); ++i)
        {
            if (act[i])
            {
                F[i].alloc = F[i].demand;
            }
        }
        return;
    }
    const double inf = std::numeric_limits<double>::infinity();
    while (nAct)
    {
        double best = inf;
        for (size_t ld = 0; ld < nl; ++ld)
        {
            lam[ld] = inf;
            if (onLd[ld].empty())
            {
                continue;
            }
            buf.clear();
            for (int i : onLd[ld])
            {
                if (act[i])
                {
                    buf.push_back(F[i].demand);
                }
            }
            if (buf.empty())
            {
                continue;
            }
            std::sort(buf.begin(), buf.end());
            double S = 0, r = std::max(0.0, rem[ld]);
            size_t n = buf.size();
            for (size_t j = 0; j < n; ++j)
            {
                if (S + buf[j] * (n - j) >= r)
                {
                    lam[ld] = std::max(0.0, r - S) / (n - j);
                    break;
                }
                S += buf[j];
            }
            best = std::min(best, lam[ld]);
        }
        if (best == inf)
        {
            for (size_t i = 0; i < F.size(); ++i)
            {
                if (act[i])
                {
                    F[i].alloc = F[i].demand;
                    act[i] = 0;
                }
            }
            break;
        }
        for (size_t ld = 0; ld < nl; ++ld)
        {
            if (lam[ld] > best * (1 + 1e-9) + 1e-12)
            {
                continue;
            }
            for (int i : onLd[ld])
            {
                if (!act[i])
                {
                    continue;
                }
                double a = std::min(F[i].demand, best);
                F[i].alloc = a;
                act[i] = 0;
                --nAct;
                for (int h : F[i].hops)
                {
                    rem[h] = std::max(0.0, rem[h] - a);
                }
            }
        }
    }
}

// ------------------------------------------------------------------------------------------
// Engine: per-second state machine
// ------------------------------------------------------------------------------------------
double Engine::Demand(int s, int64_t t, bool down)
{
    if (cfg.legacy)
    {
        return DemandTotal(s, t, down);
    }
    if (T.ne[s].isCore)
    {
        return 0;
    }
    double d = DemandTotal(s, t, down) * ns[s].coreShare;
    if (down)
    {
        d += ov.extraDemand[s]; // P-3 extra load rides the core flow
    }
    return d;
}

double Engine::DemandTotal(int s, int64_t t, bool down)
{
    const Ne& n = T.ne[s];
    if (n.isCore)
    {
        return 0;
    }
    int64_t e = Epoch(t);
    double sod = static_cast<double>(((e % 86400) + 86400) % 86400);
    double h = sod / 3600.0;
    int h0 = static_cast<int>(h) % 24;
    double fr = h - std::floor(h);
    int dow = static_cast<int>(((e / 86400) + 4) % 7); // 0 = Sunday
    double wk = (cfg.background && (dow == 0 || dow == 6)) ? C.weekendFactor : 1.0;
    double noise = std::exp(C.demandSigma * ns[s].demZ - 0.5 * C.demandSigma * C.demandSigma);
    double base = down ? ns[s].baseDown : ns[s].baseUp;
    if (cfg.legacy)
    {
        double env = C.diurnalEth[h0] * (1 - fr) + C.diurnalEth[(h0 + 1) % 24] * fr;
        double d = base * env * wk * noise;
        if (down)
        {
            d += ov.extraDemand[s];
        }
        return d;
    }
    const NeSt& q = ns[s];
    if (q.shapeShiftH != 0)
    {
        double hs = std::fmod(h - q.shapeShiftH + 48.0, 24.0);
        h0 = static_cast<int>(hs) % 24;
        fr = hs - std::floor(hs);
    }
    double e0 = std::pow(std::max(1e-6, C.diurnalEth[h0]), q.shapeK);
    double e1 = std::pow(std::max(1e-6, C.diurnalEth[(h0 + 1) % 24]), q.shapeK);
    double env = (e0 * (1 - fr) + e1 * fr) / q.shapeNorm;
    double slow = std::exp(C.slowSigma * q.demS - 0.5 * C.slowSigma * C.slowSigma);
    return base * env * wk * noise * slow;
}

void Engine::StartBin(int bin)
{
    int slot = bin % 2;
    bool netGap = false;
    static Rng rNet(HashSeed(cfg.seed, RK_NETGAP, 0));
    double un = rNet.U();
    if (!cfg.legacy)
    {
        // Phase 1 7.3: a network-wide gap starts with p = share / mean run (same gap share as before) and lasts
        // a real run length; it never overlaps a fault window (no start inside one, cut before the next)
        static int netLeft = 0;
        const double u2 = rNet.U();
        if (netLeft > 0)
        {
            netGap = true;
            --netLeft;
        }
        else if (cfg.background && un < C.netGapShare / C.netGapMeanRun)
        {
            int L = std::max(1, static_cast<int>(std::lround(C.netGapRunQ.At(u2))));
            const int64_t b0 = static_cast<int64_t>(bin) * 900;
            for (const Fault& f : faults)
            {
                const int64_t f1 = f.t1Given ? f.t1 : simS;
                if (f1 > b0 && f.t0 < b0 + 900)
                {
                    L = 0; // the first bin overlaps a fault window
                    break;
                }
                if (f.t0 >= b0 + 900 && f.t0 < b0 + static_cast<int64_t>(L) * 900)
                {
                    L = static_cast<int>((f.t0 - b0) / 900); // end before the fault window
                }
            }
            if (L > 0)
            {
                netGap = true;
                netLeft = L - 1;
                ++netGapEvents;
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"network_pm_gap\",\"target\":\"all\",\"t0\":" << b0 << ",\"t1\":"
                   << std::min<int64_t>(simS, b0 + static_cast<int64_t>(L) * 900) << ",\"params\":{\"bins\":" << L
                   << "},\"affected_ne_ids\":[],\"affected_link_ids\":[],\"root_ne_ids\":[],\"root_link_ids\":[]}";
                truthBg.push_back(os.str());
            }
        }
    }
    else if (cfg.background && un < C.netGapShare)
    {
        netGap = true;
        std::ostringstream os;
        os << "{\"id\":\"BG\",\"kind\":\"network_pm_gap\",\"target\":\"all\",\"t0\":" << bin * 900 << ",\"t1\":"
           << (bin + 1) * 900 << ",\"params\":{},\"affected_ne_ids\":[],\"affected_link_ids\":[],\"root_ne_ids\":[],"
           << "\"root_link_ids\":[]}";
        truthBg.push_back(os.str());
    }
    double meanRun = std::max(1.0, C.gapRunBins.Mean());
    double q = C.gapMissingShare / meanRun;
    for (size_t i = 0; i < ns.size(); ++i)
    {
        NeSt& s = ns[i];
        double u1 = s.rngGap.U(), u2 = s.rngGap.U();
        bool g = false;
        if (cfg.background)
        {
            if (s.gapLeft > 0)
            {
                g = true;
                --s.gapLeft;
            }
            else if (u1 < q)
            {
                int L = std::max(1, static_cast<int>(std::lround(C.gapRunBins.At(u2))));
                g = true;
                s.gapLeft = L - 1;
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"pm_gap\",\"target\":\"" << T.ne[i].id << "\",\"t0\":" << bin * 900
                   << ",\"t1\":" << std::min<int64_t>(simS, static_cast<int64_t>(bin + L) * 900)
                   << ",\"params\":{\"bins\":" << L << "},\"affected_ne_ids\":[" << T.ne[i].id
                   << "],\"affected_link_ids\":[],\"root_ne_ids\":[],\"root_link_ids\":[]}";
                truthBg.push_back(os.str());
            }
        }
        s.gap[slot] = g || netGap;
        s.powered[slot] = 0;
    }
}

void Engine::StepRF(int64_t t, int slot)
{
    const double phiS = std::exp(-1.0 / std::max(1.0, C.wanderTau));
    const double phiF = std::exp(-1.0 / std::max(1.0, C.fastTau));
    const double phiM = std::exp(-1.0 / std::max(1.0, C.mseNoiseTau));
    const double phiX = std::exp(-1.0 / (tb26 ? std::max(1.0, C.tbXpiTau) : 60.0)); // [TB] 2.6 XPI tau as a key
    const double qS = std::sqrt(1 - phiS * phiS) * C.wanderSigma;
    const double qF = std::sqrt(1 - phiF * phiF) * C.fastSigma;
    const double qM = std::sqrt(1 - phiM * phiM) * C.mseNoiseSigma;
    const double qX = std::sqrt(1 - phiX * phiX) * C.xpiNoiseSigma;
    int64_t e = Epoch(t);
    int hour = static_cast<int>((((e % 86400) + 86400) % 86400) / 3600);
    double dRsl = C.diurnalRsl[hour];
    const bool tcAtpc = RealismOn("3.2"); // [TC]
    for (size_t i = 0; i < cd.size(); ++i)
    {
        CD& c = cd[i];
        const Lk& L = T.lk[c.link];
        const LinkSt& s = ls[c.link];
        // fixed number of draws per second (common random numbers)
        double n1 = c.rng.Normal(), n2 = c.rng.Normal(), n3 = c.rng.Normal(), n4 = c.rng.Normal();
        double uEs = c.rng.U(), uNear = c.rng.U(), uForce = c.rng.U();
        double uB1 = c.rng.U(), uB2 = c.rng.U(), uB3 = c.rng.U(), uB4 = c.rng.U(); // burst parameters
        c.ws = phiS * c.ws + qS * n1;
        c.wf = phiF * c.wf + qF * n2;
        c.mn = phiM * c.mn + qM * c.tbMseMul * n3; // [TB] 2.6: tbMseMul / tbXpiMul are 1 unless 2.6 is on
        c.xn = phiX * c.xn + qX * c.tbXpiMul * n4;
        bool rxOn = !ov.neOff[c.rxNe];
        bool txOn = !ov.neOff[c.txNe] && !ov.cdTxOff[i];
        bool unitDead = ov.cdRxDead[i] != 0;
        double att = s.bgFade + s.chronic + ov.cdAtt[i] + c.ws + c.wf - dRsl;
        att += TaAtt(i, c, s, n1); // [TA] 2.1/2.7 wander structure, 2.4/6.3 background-fade offsets, 2.9 (0 when off)
        if (tb22)
        {
            att += TbScint(c, s, i); // [TB] 2.2
        }
        if (tgFlapOn)
        {
            att += tgFlapAtt[i]; // [TG] 2.3 background flap dip
        }
        double txPow = c.txNom;
        if (L.atpc && tcAtpc)
        {
            // [TC] 3.2 hold the RSL at the set-point nominal - atpcR; TX moves only beyond the dead band, and returns
            // to full power as soon as the range is used up (deep fades and faults see the full TX power)
            const double want = std::max(0.0, c.atpcR - std::max(0.0, att));
            if (want <= 0.0 || std::fabs(want - c.atpcBo) > C.tcAtpcDeadbandDb)
            {
                c.atpcBo = want;
            }
            txPow = c.txNom - c.atpcBo;
        }
        else if (L.atpc)
        {
            txPow = c.txNom - std::max(0.0, C.atpcRangeDb - std::max(0.0, att));
        }
        double rslTrue = txOn ? txPow - c.pathLoss - att : -200.0;
        bool lof = !txOn || unitDead || rslTrue < c.thr || (tgFlapOn && tgFlapLof[i]); // [TG] 2.3 non-RF flap
        double depth = c.nominal - rslTrue;
        if (L.atpc && tcAtpc && txOn)
        {
            depth -= c.txNom - txPow; // [TC] 3.2 fix: depth is the path attenuation, not the RSL deficit
        }
        double mse = 0;
        if (!lof)
        {
            mse = L.mseNom + (C.mseVsDepth.At(std::max(0.0, depth)) - mseT0) + ov.cdMseRise[i] + c.mn;
            mse = std::min(-0.1, std::max(-50.0, mse));
            if (mse > C.mseLockDb)
            {
                lof = true;
            }
        }
        if (lof)
        {
            mse = 0;
            c.prof = 0;
            c.br = 0;
        }
        else
        {
            while (c.prof > 0 && mse > L.mseReq[c.prof])
            {
                --c.prof;
            }
            while (c.prof < L.maxProfile && mse < L.mseReq[c.prof + 1] - C.acmHystDb)
            {
                ++c.prof;
            }
            c.br = L.ladder[c.prof];
        }
        if (L.acmFixed) // [TC] 3.1 configured Fixed / Regular script: no profile shift (no capacity in LOF)
        {
            c.prof = L.maxProfile;
            c.br = lof ? 0 : L.ladder[c.prof];
        }
        c.lof = lof;
        c.lofFade = lof && txOn && !unitDead; // rslTrue < thr or mse > mseLock: an RF fade, not a cut
        c.mse = mse;
        if (!thAcm.empty())
        {
            ThAcmLoop(i, t); // [TH] C4 mech=config: the storm's ACM thresholds
        }
        c.xpiLost = false;
        c.xpi = NAN;
        if (L.xpic)
        {
            bool partnerLof = c.partner >= 0 && cd[c.partner].prevLof;
            c.xpiLost = ov.cdXpicLost[i] || lof || partnerLof;
            c.xpi = c.xpiLost ? C.xpiSentinel : L.xpiNom + c.xn - 0.3 * std::max(0.0, att - 3.0);
        }
        c.rsl = unitDead ? NAN : (txOn ? std::max(-99.0, std::round(rslTrue)) : -99.0);
        c.tsl = ov.neOff[c.txNe] ? NAN : (ov.cdTxOff[i] ? -99.0 : std::round(txPow));
        // ---- G.826 raw classification of this second
        bool ses = false, es = false;
        double bbe = 0;
        if (!rxOn || lof)
        {
            ses = true;
            c.tbUasLeft = 0; // [TB] 2.8u [INT fix]: a LOF / NE-off / tx-off / dead-unit second ends a running SES run
        }
        else
        {
            if (mse > L.mseReq[0])
            {
                ses = true;
            }
            if (L.acmFixed && mse > L.mseReq[c.prof]) // [TC] 3.1 a Fixed carrier cannot shift down: errors instead
            {
                if (mse - L.mseReq[c.prof] >= C.tcFixedSesExcessDb)
                {
                    ses = true;
                }
                else
                {
                    es = true;
                    bbe += C.tcFixedBbePerEs;
                }
            }
            double margin = rslTrue - c.thr;
            // [TB] 2.8: the near-threshold SES band [ASM] is a stacked extra SES source (SES|ES 0.28-0.44 vs real
            // 0.13-0.21); off with 2.8
            if (!tb28 && margin < C.nearThrBandDb && uNear < 0.5 * (C.nearThrBandDb - margin) / C.nearThrBandDb)
            {
                ses = true;
            }
            if (c.esLeft <= 0)
            {
                double P = std::min(0.999, std::max(0.0, C.esGivenDepth.At(std::max(0.0, depth))));
                double h = -std::log(1 - P) / 900.0;
                if (uEs < h)
                {
                    int Lb = std::max(1, static_cast<int>(std::lround(C.esBurstS.At(uB1))));
                    double bt = std::max(1.0, C.bbeGivenGt0.At(uB2));
                    c.bbePerSec = bt / Lb;
                    c.esLeft = Lb;
                    c.sesAt = uB3 < C.sesPerEsBurst ? 1 + static_cast<int>(uB4 * Lb) : 0;
                    if (tb28)
                    {
                        // [TB] 2.8: BBE per errored second from data; per-burst SES share from data
                        c.bbePerSec = std::max(0.0, C.tbBbePerEsQ.At(uB2));
                        c.sesAt = uB3 < C.tbSesGivenEsDepth.At(std::max(0.0, depth)) ? 1 + static_cast<int>(uB4 * Lb) : 0;
                    }
                }
            }
            if (c.esLeft > 0)
            {
                es = true;
                bbe += c.bbePerSec;
                if (c.esLeft == c.sesAt)
                {
                    ses = true;
                }
                --c.esLeft;
            }
            if (uForce < ov.cdEsShare[i])
            {
                es = true;
                // [ASM] 10 blocks per forced errored second; [TB] 2.8: the real per-second level
                bbe += tb28 ? std::max(0.0, C.tbBbePerEsQ.At(uForce / std::max(1e-9, ov.cdEsShare[i]))) : 10;
            }
            if (tb28u && TbUasRun(c, i, att - s.chronic, c.nominal - s.chronic - c.thr, lof))
            {
                ses = true; // [TB] 2.8u: G.826 SES run (>= 10 s -> UAS), no frame loss
            }
        }
        if (ses)
        {
            es = true;
            bbe = 0; // BBE is counted outside SES
        }
        c.ses = ses;
        c.es = es;
        c.bbe = bbe;
        c.per = (lof || !rxOn) ? 1.0 : ses ? C.pktLossSesPer : es ? C.pktLossEsPer : 0.0;
        // ---- availability pipeline (G.826/G.828: 10-s back-dated entry and exit, SES/ES not counted
        //      while unavailable, state carried across bins)
        auto fin = [&](const PendSec& p) {
            RadioAcc& A = c.acc[p.slot];
            if (p.ses)
            {
                ++A.ses;
                ++A.es;
            }
            else if (p.es)
            {
                ++A.es;
                A.bbe += p.bbe;
            }
        };
        PendSec cur{slot, ses, es, bbe};
        if (!c.unavail)
        {
            if (ses)
            {
                c.pend.push_back(cur);
                if (c.pend.size() >= 10)
                {
                    for (auto& p : c.pend)
                    {
                        ++c.acc[p.slot].uas;
                    }
                    c.pend.clear();
                    c.unavail = true;
                }
            }
            else
            {
                for (auto& p : c.pend)
                {
                    fin(p);
                }
                c.pend.clear();
                fin(cur);
            }
        }
        else
        {
            if (ses)
            {
                for (auto& p : c.pend)
                {
                    ++c.acc[p.slot].uas;
                }
                c.pend.clear();
                ++c.acc[slot].uas;
            }
            else
            {
                c.pend.push_back(cur);
                if (c.pend.size() >= 10)
                {
                    for (auto& p : c.pend)
                    {
                        fin(p);
                    }
                    c.pend.clear();
                    c.unavail = false;
                }
            }
        }
        // ---- bin accumulators
        RadioAcc& A = c.acc[slot];
        // [fix] TB 3.4 stuck counters are a D5 noise layer: on a signature hop (l5) inside the fault window
        // [t0, t1) the counters use the normal thresholds (output only: no draw moves)
        const bool tbD5 = (c.tbStuckM || c.tbStuckR) && D5LinkStart(c.link, t, 0, 0);
        const double tbT1pmE = (tbD5 && c.tbStuckR) ? c.tbT1pmN : c.t1pm;
        const double tbMseThrE = (tbD5 && c.tbStuckM) ? c.tbMseThrPmN : c.tbMseThrPm;
        if (rxOn)
        {
            A.anyRx = true;
            if (!std::isnan(c.rsl))
            {
                A.rslMin = std::min(A.rslMin, c.rsl);
                A.rslMax = std::max(A.rslMax, c.rsl);
                if (c.rsl < tbT1pmE)
                {
                    ++A.rslEx;
                }
                if (c.rsl < c.t2)
                {
                    ++A.rsl2Ex;
                }
            }
            A.mseMin = std::min(A.mseMin, mse);
            A.mseMax = std::max(A.mseMax, mse);
            if (mse > (tb33 || tb34 ? tbMseThrE : c.mseThr)) // [TB] 3.3/3.4: counter threshold split from the alarm's
            {
                ++A.mseEx;
            }
            if (L.xpic)
            {
                A.xpiMin = std::min(A.xpiMin, c.xpi);
                A.xpiMax = std::max(A.xpiMax, c.xpi);
                if (c.xpi < C.xpiThreshold)
                {
                    ++A.xpiEx;
                }
            }
            if (!tb33 || TbProfSec(c, A, lof)) // [TB] 3.3: profile / bitrate over locked seconds
            {
                A.profMin = std::min(A.profMin, c.prof);
                A.profMax = std::max(A.profMax, c.prof);
                A.brMin = std::min(A.brMin, c.br);
                A.brMax = std::max(A.brMax, c.br);
            }
            // ---- NE alarm logic (receiving NE)
            int car1 = c.car + 1;
            Fsm(c.fLof, lof && (!unitDead || te.on66), 1, static_cast<int>(C.lofClearS), c.rxNe, c.link, car1, AK_RADIO_LOF, t); // [TE] 6.6
            FsmH(c.fRsl, !unitDead && c.rsl < c.tOor, !unitDead && c.rsl < c.tOor + C.alarmHystDb, 10, 10, c.rxNe, c.link,
                 car1, AK_RSL_OOR, t);
            // fix B16: `stay` was `!lof && ...`, so every LOF second counted toward
            // clearing the degrade alarm and every LOF exit re-raised it: around a deep fade the
            // degrade alarm flapped with each LOF toggle.  LOF now freezes the degrade state (it is
            // not raised during LOF, and not cleared by it).
            FsmH(c.fMse, !lof && mse > c.mseThr, lof || mse > c.mseThr - C.alarmHystDb, 10, 10, c.rxNe, c.link, car1,
                 AK_MSE_EXC, t);
            Fsm(c.fUnit, unitDead || (te.on66 && te.unitComm[i]), 1, 1, c.rxNe, c.link, car1, AK_UNIT_COMM, t); // [TE] 6.6 comm
        }
        if (!std::isnan(c.tsl))
        {
            A.anyTx = true;
            A.tslMin = std::min(A.tslMin, c.tsl);
            A.tslMax = std::max(A.tslMax, c.tsl);
            if (c.tsl < c.txNom - 3.0)
            {
                ++A.tslEx;
            }
        }
        if (cfg.emit1s)
        {
            fDbgRf << e << ',' << L.id << ',' << (c.car + 1) << ',' << (c.dir == 1 ? 'A' : 'Z') << ','
                   << (std::isnan(c.rsl) ? std::string() : Fmt(c.rsl, 0)) << ',' << Fmt(rslTrue < -150 ? NAN : rslTrue, 2)
                   << ',' << Fmt(mse, 2) << ',' << c.prof << ',' << Fmt(c.br, 3) << ',' << (lof ? 1 : 0) << ','
                   << (es ? 1 : 0) << ',' << (ses ? 1 : 0) << ',' << (c.unavail ? 1 : 0) << '\n';
        }
    }
    for (auto& c : cd)
    {
        c.prevLof = c.lof;
    }
}

// ------------------------------------------------------------------------------------------ [TA] track TA
// realism v2 track TA (radio structure), see struct TaState.
// Calibration keys (built-in defaults below; source tags [DATA]/[INF]/[ASM] in the notes):
//   realism_2_1.shared_var_share, realism_2_4.bg_log_offset_sd, realism_6_3.{carrier_log_sd, carrier_tau_s,
//   rcf_fast_share, rcf_slow_s}, realism_2_9.{link_share, min_db, max_db, duty, on_mean_s}; 2.7 reads the existing
//   wander.sigma_db_per_link and wander.tau_s_per_link quantiles (p10..p90).
static double TaU01(uint64_t h) // [TA] hash -> uniform [0, 1)
{
    return static_cast<double>(h >> 11) * (1.0 / 9007199254740992.0);
}

void Engine::TaInit()
{
    TaState& a = ta;
    if (cfg.legacy)
    {
        return; // every step off and no calibration record added: the legacy manifest is unchanged
    }
    a.on21 = RealismOn("2.1");
    a.on27 = RealismOn("2.7");
    a.on24 = RealismOn("2.4") && cfg.background != 0;
    a.on63 = RealismOn("6.3");
    a.on29 = RealismOn("2.9") && cfg.background != 0;
    a.any = a.on21 || a.on27 || a.on24 || a.on63 || a.on29;
    if (!a.any)
    {
        return;
    }
    a.share21 = std::min(0.98, std::max(0.0, C.Num("realism_2_1.shared_var_share", 0.65,
                                                   "[DATA] 2.1: clear-air A/Z corr p50 Network A 0.45")));
    a.sig24 = std::max(0.0, C.Num("realism_2_4.bg_log_offset_sd", 0.135,
                                  "[DATA] 2.4: far-end LOF per episode Network A 0.46"));
    a.sig63 = std::max(0.0, C.Num("realism_6_3.carrier_log_sd", 0.10,
                                  "[ASM] 6.3 per-carrier fade depth spread (LOF with MC ABC LOF 0.38-0.41 for 0-0.2)"));
    a.rcfFast = std::min(1.0, std::max(0.0, C.Num("realism_6_3.rcf_fast_share", 0.35,
                                                  "[DATA] 6.3: same-NE RCF of LOF >= 5 min Network A 0.20")));
    a.rcfSlowS = std::max(5.0, C.Num("realism_6_3.rcf_slow_s", 3600, "[ASM] 6.3 missing-frame time of a slow episode"));
    a.share29 = std::min(1.0, std::max(0.0, C.Num("realism_2_9.link_share", 0.02,
                                                  "[INF] 2.9 few links hold most one-sided deep bins")));
    a.minDb29 = C.Num("realism_2_9.min_db", 10, "[INF] 2.9 one-sided deep bin >= 10 dB");
    a.maxDb29 = std::max(a.minDb29, C.Num("realism_2_9.max_db", 20, "[ASM] 2.9 upper depth"));
    a.duty29 = std::min(1.0, std::max(0.001, C.Num("realism_2_9.duty", 0.15, "[INF] 2.9 Network A: share of the bins of such a link")));
    a.onMeanS29 = std::max(60.0, C.Num("realism_2_9.on_mean_s", 10800, "[ASM] 2.9 mean degradation episode"));
    const size_t nl = T.lk.size(), nc = cd.size();
    a.phi0 = std::exp(-1.0 / std::max(1.0, C.wanderTau));
    a.q0 = std::sqrt(1 - a.phi0 * a.phi0);
    a.sigL.assign(nl, C.wanderSigma);
    a.phiL.assign(nl, a.phi0);
    a.qL.assign(nl, a.q0);
    a.wL.assign(nl, 0.0);
    a.rngL.resize(nl);
    Quant qs, qt;
    if (a.on27)
    {
        qs = C.Q("wander.sigma_db_per_link", Quant(), "[none] 2.7 keeps the population sigma without it");
        qt = C.Q("wander.tau_s_per_link", Quant(), "[none] 2.7 keeps the population tau without it");
    }
    for (size_t l = 0; l < nl; ++l)
    {
        const Lk& L = T.lk[l];
        if (!L.isRadio)
        {
            continue;
        }
        const uint64_t ia = static_cast<uint64_t>(T.ne[L.a].id), ib = static_cast<uint64_t>(T.ne[L.b].id);
        if (a.on27)
        {
            Rng r(HashSeed(cfg.seed, RK_TA_WANDER_PAR, ia, ib));
            const double uS = r.U(), uT = r.U(); // [ASM] sigma and tau drawn independently
            if (qs.Ok())
            {
                a.sigL[l] = std::max(0.0, qs.At(uS));
            }
            if (qt.Ok())
            {
                const double tau = std::min(30.0 * 86400.0, std::max(60.0, qt.At(uT)));
                a.phiL[l] = std::exp(-1.0 / tau);
                a.qL[l] = std::sqrt(1 - a.phiL[l] * a.phiL[l]);
            }
        }
        if (a.on21)
        {
            a.rngL[l] = Rng(HashSeed(cfg.seed, RK_TA_LINK_WANDER, ia, ib));
            a.wL[l] = a.rngL[l].Normal(); // stationary start
        }
    }
    a.u.assign(nc, 0.0);
    a.g.assign(nc, 0.0);
    a.v.assign(nc, 0.0);
    a.os.assign(nc, 0.0);
    a.rngC.resize(nc);
    a.bgPrev.assign(nl, 0);
    for (size_t i = 0; i < nc; ++i)
    {
        const CD& c = cd[i];
        const Lk& L = T.lk[c.link];
        const uint64_t id = static_cast<uint64_t>(T.ne[L.a].id) * 1000003ULL + static_cast<uint64_t>(T.ne[L.b].id);
        a.u[i] = C.wanderSigma > 0 ? c.ws / C.wanderSigma : 0.0; // c.ws's stationary start as a unit process
        if (a.on24)
        {
            Rng r(HashSeed(cfg.seed, RK_TA_ASYM, id, static_cast<uint64_t>(c.car), static_cast<uint64_t>(c.dir)));
            a.g[i] = a.sig24 * r.Normal();
        }
        if (a.on63 && L.nCar >= 2)
        {
            a.rngC[i] = Rng(HashSeed(cfg.seed, RK_TA_CARRIER, id, static_cast<uint64_t>(c.car), static_cast<uint64_t>(c.dir)));
        }
    }
    a.rcfNeed.assign(nl, 5);
    a.rcfLast.assign(nl, -10);
    if (a.on29 && a.share29 > 0)
    {
        // [fix] class membership as in the twin; an on-interval of a D5 signature hop that would start inside
        // [t0 - 900, t1 + 300) is dropped (start rule; was: the hop out of the class for the whole run)
        std::set<int> badLink, badNe;
        for (size_t l = 0; l < nl; ++l)
        {
            const Lk& L = T.lk[l];
            // and never on a chronic link (its own labelled background class)
            if (!L.isRadio || L.nCar < 1 || ls[l].chronic > 0 || badLink.count(static_cast<int>(l)) || badNe.count(L.a) ||
                badNe.count(L.b))
            {
                continue;
            }
            Rng r(HashSeed(cfg.seed, RK_TA_ONESIDED, static_cast<uint64_t>(T.ne[L.a].id), static_cast<uint64_t>(T.ne[L.b].id)));
            if (r.U() >= a.share29)
            {
                continue;
            }
            TaState::OneSided o;
            o.link = static_cast<int>(l);
            o.dir = r.U() < 0.5 ? 0 : 1;
            o.db = a.minDb29 + r.U() * (a.maxDb29 - a.minDb29);
            if (a.duty29 >= 0.999)
            {
                TaD5Split(static_cast<int>(l), 0, simS, o.on); // [fix] without the D5 windows of the hop
            }
            else
            {
                // alternating renewal process, stationary start: on ~ Exp(on_mean_s), off ~ Exp(on_mean_s (1-duty)/duty)
                const double offMean = a.onMeanS29 * (1 - a.duty29) / a.duty29;
                bool on = r.U() < a.duty29;
                double tt = 0;
                while (tt < static_cast<double>(simS))
                {
                    const double d = -std::log(r.UOpen()) * (on ? a.onMeanS29 : offMean);
                    const int64_t t0 = static_cast<int64_t>(std::llround(tt));
                    const int64_t t1 = std::min<int64_t>(simS, static_cast<int64_t>(std::llround(tt + d)));
                    if (on && t1 > t0)
                    {
                        TaD5Split(static_cast<int>(l), t0, t1, o.on); // [fix] without the D5 windows of the hop
                    }
                    tt += d;
                    on = !on;
                }
            }
            const int rx = o.dir == 0 ? L.b : L.a;
            for (const auto& e : o.on)
            {
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"one_sided_degradation\",\"target\":\"" << L.id << "\",\"t0\":" << e.first
                   << ",\"t1\":" << e.second << ",\"params\":{\"extra_db\":" << Fmt(o.db, 1) << ",\"rx_ne\":" << T.ne[rx].id
                   << ",\"step\":\"2.9\"},\"affected_ne_ids\":[" << T.ne[rx].id << "],\"affected_link_ids\":[\"" << L.id
                   << "\"],\"root_ne_ids\":[],\"root_link_ids\":[\"" << L.id << "\"]}";
                truthBg.push_back(os.str());
            }
            a.one.push_back(o);
        }
    }
}

void Engine::TaStepLinks(int64_t t)
{
    TaState& a = ta;
    if (!a.any)
    {
        return;
    }
    if (a.on21)
    {
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            if (!T.lk[l].isRadio)
            {
                continue;
            }
            const double phi = a.on27 ? a.phiL[l] : a.phi0, q = a.on27 ? a.qL[l] : a.q0;
            a.wL[l] = phi * a.wL[l] + q * a.rngL[l].Normal(); // one draw per link per second
        }
    }
    if (a.on63 && cfg.background)
    {
        // a new background fade episode of a multi-carrier link draws one depth factor per carrier (both directions
        // alike: direction asymmetry is 2.4's); no change inside an episode, so no extra LOF flapping
        for (size_t l = 0; l < T.lk.size(); ++l)
        {
            const Lk& L = T.lk[l];
            if (!L.isRadio || L.nCar < 2)
            {
                continue;
            }
            const bool on = ls[l].bgFade > 0;
            if (on && !a.bgPrev[l])
            {
                for (int k = 0; k < L.nCar; ++k)
                {
                    const int c0 = CdIndex(static_cast<int>(l), k, 0);
                    a.v[c0] = a.rngC[c0].Normal();
                    a.v[CdIndex(static_cast<int>(l), k, 1)] = a.v[c0];
                }
            }
            a.bgPrev[l] = on;
        }
    }
    if (a.on29)
    {
        for (const auto& o : a.one)
        {
            double x = 0;
            for (const auto& e : o.on)
            {
                if (t >= e.first && t < e.second)
                {
                    x = o.db;
                    break;
                }
            }
            for (int k = 0; k < T.lk[o.link].nCar; ++k)
            {
                a.os[CdIndex(o.link, k, o.dir)] = x;
            }
        }
    }
}

// extra attenuation (dB) of carrier-direction i this second; 0 exactly when every TA step is off
double Engine::TaAtt(size_t i, const CD& c, const LinkSt& s, double n1)
{
    TaState& a = ta;
    if (!a.any)
    {
        return 0.0;
    }
    const int l = c.link;
    const Lk& L = T.lk[l];
    if (!L.isRadio)
    {
        return 0.0;
    }
    double d = 0;
    if (a.on27)
    {
        a.u[i] = a.phiL[l] * a.u[i] + a.qL[l] * n1; // c.ws's own innovation (common random numbers), per-link tau
    }
    if (a.on21 || a.on27)
    {
        // slow wander = sigma_l (sqrt(1-s) own + sqrt(s) shared): total sigma kept, A/Z and carrier correlation s
        const double sh = a.on21 ? a.share21 : 0.0;
        const double own = a.on27 ? a.sigL[l] * a.u[i] : c.ws;
        const double shared = (a.on27 ? a.sigL[l] : C.wanderSigma) * a.wL[l];
        d += std::sqrt(1.0 - sh) * own + std::sqrt(sh) * shared - c.ws;
    }
    if (s.bgFade > 0 && (a.on24 || a.on63))
    {
        // background-fade attenuation only (s.bgFade), never ov.cdAtt (faults) nor the LOF threshold
        double lg = a.on24 ? a.g[i] : 0.0;
        if (a.on63 && L.nCar >= 2)
        {
            lg += a.sig63 * a.v[i];
        }
        d += (std::exp(lg) - 1.0) * s.bgFade;
    }
    if (a.on29)
    {
        d += a.os[i];
    }
    return d;
}

// raise debounce (s) of remote comm failure at one link side; 5 s (the old rule) when 6.3 is off, for every
// episode with a scripted overlay on the link or its NEs (scenario pop-ups and timing kept), and for a background-only
// episode with probability rcf_fast_share; otherwise the episode needs rcf_slow_s seconds without frames.
// One draw per no-frame episode of the LINK (either side; both sides share it, so the far-end RCF share stays high
// as in the data): a hash of (link, episode start), so a fault never shifts a later background draw.
int Engine::TaRcfRaiseS(int l, int side, bool noFrames, int64_t t)
{
    TaState& a = ta;
    static_cast<void>(side);
    if (!a.on63 || !noFrames)
    {
        return 5;
    }
    const Lk& L = T.lk[l];
    if (t - a.rcfLast[l] > 1)
    {
        const uint64_t id = static_cast<uint64_t>(T.ne[L.a].id) * 1000003ULL + static_cast<uint64_t>(T.ne[L.b].id);
        const double u = TaU01(HashSeed(cfg.seed, RK_TA_RCF, id, static_cast<uint64_t>(t)));
        a.rcfNeed[l] = u < a.rcfFast ? 5 : static_cast<int>(std::lround(a.rcfSlowS));
    }
    a.rcfLast[l] = t;
    // [INT] merged list: the Overlay fields above cover every scripted way to stop frames in the merged tracks (no
    // track adds an Overlay field: TE 6.4-6.6 drive neOff / cdRxDead / cdTxOff, TH P-29 cdMseRise / cdEsShare, TF only
    // traffic); the track-private per-second scripted states are added here too: TG C1 L3 down (P-26, tgL3Down) and
    // TE 6.6 mode=comm (te.unitComm).  Background-only states (TG 2.3 flaps, TC 2.5 fades, TA 2.9) stay background.
    // [fix] the overlays of the alarm-silent faults stop no frames and are not counted: ov.lkBlackhole (P-11)
    // and ov.capLimit (P-4) have no other writer; the P-29 part of cdMseRise and the P-5 / P-29 part of cdEsShare are
    // left out (cdMseRiseSil, cdEsShareNS).  Otherwise a background no-frame episode (a TC 2.5 fade) on their hop
    // raised RCF after 5 s in the case and after the drawn rcf_slow_s in the twin.  Unchanged without a silent fault.
    bool scripted = ov.neOff[L.a] || ov.neOff[L.b] || ov.lkRouteDown[l] ||
                    (static_cast<size_t>(l) < tgL3Down.size() && tgL3Down[l]);
    for (int k = 0; k < L.nCar && !scripted; ++k)
    {
        for (int d = 0; d < 2; ++d)
        {
            const int ci = CdIndex(l, k, d);
            const bool mseNS = ov.cdMseRiseSil[ci] == 0 ? ov.cdMseRise[ci] != 0
                                                        : std::fabs(ov.cdMseRise[ci] - ov.cdMseRiseSil[ci]) > 1e-9;
            if (ov.cdAtt[ci] != 0 || ov.cdTxOff[ci] || ov.cdRxDead[ci] || mseNS || ov.cdXpicLost[ci] ||
                ov.cdEsShareNS[ci] > 0 || (static_cast<size_t>(ci) < te.unitComm.size() && te.unitComm[ci]))
            {
                scripted = true;
            }
        }
    }
    return scripted ? 5 : a.rcfNeed[l];
}
// ------------------------------------------------------------------------------------------ [TA] end

void Engine::StepLinks(int64_t t)
{
    for (size_t l = 0; l < T.lk.size(); ++l)
    {
        const Lk& L = T.lk[l];
        LinkSt& s = ls[l];
        bool offA = ov.neOff[L.a], offB = ov.neOff[L.b];
        for (int d = 0; d < 2; ++d)
        {
            double cap = 0, per = 1;
            if (L.isRadio)
            {
                double sum = 0, mx = 0, wp = 0;
                for (int k = 0; k < L.nCar; ++k)
                {
                    const CD& c = cd[CdIndex(static_cast<int>(l), k, d)];
                    sum += c.br;
                    mx = std::max(mx, c.br);
                    wp += c.br * c.per;
                }
                cap = (L.protection == "1+1") ? mx : sum;
                per = sum > 0 ? wp / sum : 1.0;
            }
            else
            {
                cap = (offA || offB || ov.lkWiredDown[l]) ? 0 : L.capMbps;
                per = cap > 0 ? 0 : 1;
            }
            s.air[d] = cap;
            cap = std::min(cap, ov.capLimit[l * 2 + d]);
            s.cap[d] = cap;
            s.per[d] = per;
        }
        bool raw = s.cap[0] > 0 && s.cap[1] > 0 && !offA && !offB && !ov.lkWiredDown[l] && !ov.lkRouteDown[l] &&
                   !tgL3Down[l]; // [TG] C1
        if (tgAdjOn && t > 0)
        {
            TgAdjStep(static_cast<int>(l), raw, t); // [TG] 6.1 adjacency state machine
        }
        else if (t == 0)
        {
            s.routeUp = raw;
            s.cleanRun = 0;
            routeDirty = true;
        }
        else if (s.routeUp && !raw)
        {
            s.routeUp = false;
            s.cleanRun = 0;
            routeDirty = true;
        }
        else if (!s.routeUp)
        {
            if (raw)
            {
                if (++s.cleanRun >= static_cast<int>(C.routeHoldS))
                {
                    s.routeUp = true;
                    routeDirty = true;
                }
            }
            else
            {
                s.cleanRun = 0;
            }
        }
        s.rawUp = raw;
        if (L.isRadio)
        {
            for (int side = 0; side < 2; ++side) // side A (NE a) receives direction 1
            {
                int ne = side == 0 ? L.a : L.b;
                if (ov.neOff[ne])
                {
                    continue;
                }
                bool noFrames = s.cap[side == 0 ? 1 : 0] <= 0;
                Fsm(s.fRem[side], noFrames, TaRcfRaiseS(static_cast<int>(l), side, noFrames, t), 10, ne, static_cast<int>(l), 0, AK_REMOTE_COMM, t); // [TA] 6.3 (5 s when off)
                if (L.nCar >= 2)
                {
                    Fsm(s.fMc[side], noFrames, 1, 3, ne, static_cast<int>(l), 0, AK_MC_ABC_LOF, t);
                }
            }
        }
        for (int side = 0; side < 2; ++side)
        {
            int ne = side == 0 ? L.a : L.b;
            if (ov.neOff[ne])
            {
                continue;
            }
            bool cond = ((ov.lkPortSide[l] >> side) & 1) || (!L.isRadio && ov.lkWiredDown[l]);
            Fsm(s.fPort[side], cond, 1, 1, ne, static_cast<int>(l), 0, AK_ETH_LOC, t);
        }
    }
}

void Engine::StepReach(int64_t t)
{
    for (int n : T.order)
    {
        const Ne& e = T.ne[n];
        bool f;
        if (ov.neOff[n])
        {
            f = false;
        }
        else if (e.isCore)
        {
            f = true;
        }
        else if (e.father < 0)
        {
            f = false;
        }
        else
        {
            f = ns[e.father].fwd && (e.treeLink < 0 || ls[e.treeLink].routeUp);
        }
        ns[n].fwd = f;
        ns[n].reach = f && !ov.neMgmtOff[n];
    }
    const int P = std::max(1, static_cast<int>(C.pollPeriod));
    for (size_t n = 0; n < ns.size(); ++n)
    {
        NeSt& s = ns[n];
        if (!s.reach && (s.prevReach || t == 0))
        {
            s.unreachSince = t;
        }
        if (s.reach && !s.prevReach && s.unreachSince >= 0)
        {
            reach.emplace_back(static_cast<int>(n), s.unreachSince, t);
            s.unreachSince = -1;
        }
        s.prevReach = s.reach;
        if (tdOn11) // [TD] 1.1: fast detection, slow clear (replaces the poll block below)
        {
            TdLc(static_cast<int>(n), t);
            continue;
        }
        // NMS polling: lost_contact raised at the first failed poll, delayed per hop below the
        // highest unreachable ancestor (polling order); cleared at the first successful poll
        if (t >= s.pollPhase && (t - s.pollPhase) % P == 0)
        {
            if (!s.reach && !s.lcOpen && s.lcPendingAt < 0)
            {
                int h = 0, x = static_cast<int>(n);
                while (T.ne[x].father >= 0 && !ns[T.ne[x].father].fwd)
                {
                    x = T.ne[x].father;
                    ++h;
                }
                s.lcPendingAt = t + static_cast<int64_t>(std::llround(h * C.pollDelayPerHop));
            }
            if (s.reach)
            {
                if (s.lcOpen)
                {
                    Clear(s.lcEv, t);
                    s.lcOpen = false;
                    s.lcEv = -1;
                }
                s.lcPendingAt = -1;
            }
        }
        if (s.lcPendingAt >= 0 && t >= s.lcPendingAt)
        {
            if (!s.reach)
            {
                s.lcEv = Raise(static_cast<int>(n), -1, 0, AK_LOST_CONTACT, t);
                s.lcOpen = true;
            }
            s.lcPendingAt = -1;
        }
    }
}

static size_t g_pendIdx = 0;

void Engine::StepNeAlarms(int64_t t)
{
    for (size_t n = 0; n < ns.size(); ++n)
    {
        if (ov.neOff[n])
        {
            continue;
        }
        NeSt& s = ns[n];
        int ni = static_cast<int>(n);
        const bool holdWas = s.fNe[NA_SYNC].on;
        if (ov.neSync[n] && s.syncSince < 0)
        {
            s.syncSince = t;
        }
        else if (!ov.neSync[n])
        {
            s.syncSince = -1;
        }
        Fsm(s.fNe[NA_SYNC], ov.neSync[n], 1, 1, ni, -1, 0, AK_SYNC_HOLD, t);
        if (!cfg.legacy && !holdWas && s.fNe[NA_SYNC].on && !C.holdComp.empty())
        {
            // Phase 1 5.6: holdover companions (sync quality change 5011, T0 quality changed 5013) within 120 s,
            // signed lag from the real data (mostly just before the holdover), never before the sync loss
            for (const auto& hc : C.holdComp)
            {
                Rng r(HashSeed(cfg.seed, RK_HOLD_COMP, static_cast<uint64_t>(T.ne[n].id), static_cast<uint64_t>(t), StrHash(hc.first)));
                if (r.U() >= hc.second)
                {
                    continue;
                }
                auto lq = C.holdLag.find(hc.first);
                int64_t lag = (lq != C.holdLag.end() && lq->second.Ok()) ? static_cast<int64_t>(std::llround(lq->second.At(r.U()))) : 0;
                PendAlarm p;
                p.t = std::max<int64_t>(std::max<int64_t>(0, s.syncSince), t + lag);
                p.ne = ni;
                p.key = -1;
                p.keyStr = hc.first;
                p.dur = 0;
                DrawAlarmState(p, HashSeed(cfg.seed, RK_HOLD_COMP, static_cast<uint64_t>(T.ne[n].id), static_cast<uint64_t>(t), StrHash(hc.first) + 1));
                ++holdCompRaised;
                if (p.t <= t)
                {
                    EmitPend(p); // already due (events.csv is sorted by raise time when written)
                }
                else
                {
                    pendLater.push_back(p);
                }
            }
        }
        Fsm(s.fNe[NA_TEMP], ov.neTemp[n], 1, 1, ni, -1, 0, AK_TEMP, t);
        Fsm(s.fNe[NA_UV], ov.neUV[n], 1, 1, ni, -1, 0, AK_UNDER_V, t);
        Fsm(s.fNe[NA_PORT], ov.nePort[n], 1, 1, ni, -1, 0, AK_ETH_LOC, t);
    }
    TdPostNe(t); // [TD] 5.1 link end of NE-scope raises, 5.5 Ethernet companions
    while (g_pendIdx < pendAlarms.size() && pendAlarms[g_pendIdx].t <= t)
    {
        const PendAlarm& p = pendAlarms[g_pendIdx++];
        if (ov.neOff[p.ne])
        {
            continue;
        }
        // realism v1 (0.7b): a scheduled raise is not added on top of the same alarm the state machine
        // already holds on that NE / link end (Network B: remote comm failure at minute 07 during a fade)
        if (p.sched && FsmHolds(p.key, p.ne, p.link))
        {
            ++schedHeld;
            continue;
        }
        EmitPend(p);
        // Phase 1 5.4: a config backup start begins one coupled sequence on the same NE / link end in the real
        // order (created, transfer command, in progress, successful), each step with its real share and lag
        if (SeqOn() && p.keyStr == C.seqSteps[0])
        {
            int64_t last = p.t;
            for (size_t k = 1; k < C.seqSteps.size(); ++k)
            {
                const std::string& sk = C.seqSteps[k];
                Rng r(HashSeed(cfg.seed, RK_CFG_SEQ, static_cast<uint64_t>(T.ne[p.ne].id) * 7919ULL + static_cast<uint64_t>(p.link + 1),
                               static_cast<uint64_t>(p.t), k));
                auto sh = C.seqShare.find(sk);
                if (r.U() >= (sh == C.seqShare.end() ? 1.0 : sh->second))
                {
                    continue;
                }
                auto lq = C.seqLag.find(sk);
                int64_t lag = (lq != C.seqLag.end() && lq->second.Ok()) ? static_cast<int64_t>(std::llround(lq->second.At(r.U()))) : 20;
                PendAlarm q;
                q.t = std::max(last + 1, p.t + lag); // the real order (in order on 99.98 % of Network A sequences)
                last = q.t;
                q.ne = p.ne;
                q.link = p.link;
                q.key = sk == kAlarmKeys[AK_CONFIG_CREATED] ? AK_CONFIG_CREATED : -1;
                q.keyStr = sk;
                q.dur = 0;
                DrawAlarmState(q, HashSeed(cfg.seed, RK_CFG_SEQ, static_cast<uint64_t>(T.ne[p.ne].id), static_cast<uint64_t>(q.t), k + 100));
                ++seqRaised;
                if (q.t < simS)
                {
                    pendLater.push_back(q);
                }
            }
        }
    }
    // follow-ups (5.4, 5.6) are inserted after the loop: the reference p above points into pendAlarms
    for (const PendAlarm& q : pendLater)
    {
        auto it = std::upper_bound(pendAlarms.begin() + static_cast<std::ptrdiff_t>(g_pendIdx), pendAlarms.end(), q,
                                   [](const PendAlarm& a, const PendAlarm& b) { return a.t < b.t; });
        pendAlarms.insert(it, q);
    }
    pendLater.clear();
}

void Engine::EmitPend(const PendAlarm& p)
{
    if (TdThin(p)) // [TD] 5.5: promoted keys keep only their unexplained nuisance share
    {
        return;
    }
    // state -1 = the old rule (EVENT when dur <= 0); realism v1 (0.7a): drawn STATE, CLEARED may last 0 s
    const bool instant = p.state < 0 ? p.dur <= 0 : p.state == 0;
    const bool clears = p.state < 0 ? p.dur > 0 : p.state == 1;
    int ev = Raise(p.ne, p.link, 0, p.key, p.t, instant);
    events[ev].keyStr = p.keyStr;
    if (p.key == AK_CONFIG_BACKUP && p.pairCreated && !SeqOn() && p.t + 20 < simS)
    {
        Raise(p.ne, p.link, 0, AK_CONFIG_CREATED, p.t + 20, true);
    }
    if (clears && p.t + p.dur < simS)
    {
        events[ev].cleared = p.t + p.dur;
    }
}

void Engine::Recompute()
{
    Route(parentLink, parentNe);
    ++routeChanges;
}

// shortest-path trees from every core over the links in routing (writes pLink / pNe only)
void Engine::Route(std::vector<std::vector<int>>& pLink, std::vector<std::vector<int>>& pNe) const
{
    RouteFrom(T.cores, pLink, pNe);
}

// shortest-path trees from each source in srcs (same weights and tie rule as the core trees)
void Engine::RouteFrom(const std::vector<int>& srcs, std::vector<std::vector<int>>& pLink,
                       std::vector<std::vector<int>>& pNe, int skipLink) const
{
    const int N = static_cast<int>(T.ne.size());
    using P = std::pair<double, int>;
    for (size_t c = 0; c < srcs.size(); ++c)
    {
        auto& pl = pLink[c];
        auto& pn = pNe[c];
        std::fill(pl.begin(), pl.end(), -1);
        std::fill(pn.begin(), pn.end(), -1);
        int src = srcs[c];
        if (ov.neOff[src])
        {
            continue;
        }
        std::vector<double> dist(N, 1e18);
        std::priority_queue<P, std::vector<P>, std::greater<P>> pq;
        dist[src] = 0;
        pn[src] = src;
        pq.push({0, src});
        while (!pq.empty())
        {
            auto [d, x] = pq.top();
            pq.pop();
            if (d > dist[x])
            {
                continue;
            }
            for (int l : T.ne[x].links)
            {
                if (!ls[l].routeUp || l == skipLink) // [fix] skipLink (-1 in every engine call): D5Build only
                {
                    continue;
                }
                int y = T.lk[l].a == x ? T.lk[l].b : T.lk[l].a;
                if (ov.neOff[y])
                {
                    continue;
                }
                double nd = d + T.lk[l].weight;
                if (nd < dist[y] - 1e-9 || (std::fabs(nd - dist[y]) < 1e-9 && T.ne[x].id < T.ne[pn[y] >= 0 ? pn[y] : x].id))
                {
                    dist[y] = nd;
                    pl[y] = l;
                    pn[y] = x;
                    pq.push({nd, y});
                }
            }
        }
    }
}

// ------------------------------------------------------------------------------------------
// P-1 rework: leaf-to-leaf VPN flows.
// Policy of the original simulator: every spoke (degree-1,
// non-core, neighbour of degree >= 2) sources one VPN to its farthest leaf behind a different hub
// (>= --vpnMinHops hops, relaxed down to 1 if none); extra VPNs between random spokes and random
// valid leaves: N x U{12..38} % + bonus, at least spokes/3 (--vpnExtra=0 disables them).  A source with m VPNs moves --vpnShare of its demand onto them
// (vpnShare/m each) and keeps 1 - vpnShare on its core flows, so its total demand is unchanged.
// Forward (src->dst) carries the source's upstream share, reverse (dst->src) its downstream share.
// Paths: shortest path over links in routing, same weights and tie rule as the core trees,
// recomputed whenever routing changes; every change is written to vpn_paths.csv.
// ------------------------------------------------------------------------------------------
void Engine::SelectVpns()
{
    const int N = static_cast<int>(T.ne.size());
    vpnSlot.assign(N, -1);
    if (cfg.vpnShare <= 0)
    {
        return;
    }
    std::vector<int> leaves;
    for (int i = 0; i < N; ++i)
    {
        if (!T.ne[i].isCore && T.ne[i].links.size() == 1)
        {
            int l0 = T.ne[i].links[0];
            int nb = T.lk[l0].a == i ? T.lk[l0].b : T.lk[l0].a;
            if (T.ne[nb].links.size() >= 2) // spoke: its neighbour is a hub or relay (original rule)
            {
                leaves.push_back(i);
            }
        }
    }
    if (leaves.size() < 2)
    {
        return;
    }
    auto other = [&](int l, int x) { return T.lk[l].a == x ? T.lk[l].b : T.lk[l].a; };
    auto hub = [&](int x) { return other(T.ne[x].links[0], x); };
    auto bfs = [&](int src) {
        std::vector<int> d(N, -1);
        std::deque<int> q{src};
        d[src] = 0;
        while (!q.empty())
        {
            int x = q.front();
            q.pop_front();
            for (int l : T.ne[x].links)
            {
                int y = other(l, x);
                if (d[y] < 0)
                {
                    d[y] = d[x] + 1;
                    q.push_back(y);
                }
            }
        }
        return d;
    };
    // valid destinations: another leaf behind a different hub, at least minH hops away.
    // farthest = true: the farthest valid leaf (first in id order on ties); else a random valid one.
    auto pick = [&](int src, int minH, bool farthest, Rng* r, int& hops) -> int {
        std::vector<int> d = bfs(src);
        std::vector<int> c;
        int best = -1;
        for (int y : leaves)
        {
            if (y != src && hub(y) != hub(src) && d[y] >= minH)
            {
                c.push_back(y);
                if (best < 0 || d[y] > d[best])
                {
                    best = y;
                }
            }
        }
        if (c.empty())
        {
            return -1;
        }
        int y = farthest || !r ? best : c[std::min(c.size() - 1, static_cast<size_t>(r->U() * static_cast<double>(c.size())))];
        hops = d[y];
        return y;
    };
    // phase 1 (original): one VPN per spoke to its farthest valid leaf, relaxing 5 -> 1 hops if needed
    // [TG] 6.11 --vpnPolicy=hub: to the spoke's aggregation hub instead (farthest leaf if it has none)
    if (cfg.vpnPolicy != "leaf" && cfg.vpnPolicy != "hub")
    {
        Die("--vpnPolicy must be leaf or hub");
    }
    tgHubPolicy = cfg.vpnPolicy == "hub" && RealismOn("6.11");
    for (int x : leaves)
    {
        int h = 0, y = -1;
        if (tgHubPolicy)
        {
            y = TgHubOf(x, h);
        }
        const bool hubDst = y >= 0;
        for (int minH = cfg.vpnMinHops; minH >= 1 && y < 0; --minH)
        {
            y = pick(x, minH, true, nullptr, h);
        }
        if (y < 0)
        {
            continue;
        }
        Vpn v;
        v.id = static_cast<int>(vpns.size()) + 1;
        v.src = x;
        v.dst = y;
        v.hops = h;
        v.kind = hubDst ? "hub" : "leaf";
        tgHubVpns += hubDst ? 1 : 0;
        vpns.push_back(v);
    }
    // phase 2 (original): extra VPNs = N x U{12..38} % + U{0..max(8, N/16)}, at least leaves/3,
    // random spoke to a random valid leaf (>= vpnMinHops), at most 25 attempts per target VPN
    if (cfg.vpnExtra)
    {
        Rng r(HashSeed(cfg.seed, RK_VPN, 0, 1));
        int pct = 12 + std::min(26, static_cast<int>(r.U() * 27.0));
        int bonusMax = std::max(8, N / 16);
        int target = N * pct / 100 + std::min(bonusMax, static_cast<int>(r.U() * (bonusMax + 1)));
        target = std::max(target, static_cast<int>(leaves.size()) / 3);
        int made = 0, attempts = 0, maxAttempts = target * 25 + static_cast<int>(leaves.size());
        while (made < target && attempts < maxAttempts)
        {
            ++attempts;
            int x = leaves[std::min(leaves.size() - 1, static_cast<size_t>(r.U() * static_cast<double>(leaves.size())))];
            int h = 0, y = pick(x, cfg.vpnMinHops, false, &r, h);
            if (y < 0)
            {
                continue;
            }
            Vpn v;
            v.id = static_cast<int>(vpns.size()) + 1;
            v.src = x;
            v.dst = y;
            v.hops = h;
            v.kind = "extra";
            vpns.push_back(v);
            ++made;
        }
    }
    std::vector<int> cnt(N, 0);
    for (auto& v : vpns)
    {
        ++cnt[v.src];
    }
    for (auto& v : vpns)
    {
        v.share = cfg.vpnShare / cnt[v.src];
        if (vpnSlot[v.src] < 0)
        {
            vpnSlot[v.src] = static_cast<int>(vpnSrcs.size());
            vpnSrcs.push_back(v.src);
        }
    }
    for (int i = 0; i < N; ++i)
    {
        if (cnt[i] > 0)
        {
            ns[i].coreShare = 1.0 - cfg.vpnShare;
        }
    }
    vpnPLink.assign(vpnSrcs.size(), std::vector<int>(N, -1));
    vpnPNe.assign(vpnSrcs.size(), std::vector<int>(N, -1));
    vpnLastPath.assign(vpns.size(), std::string("?"));
}

// node path src..dst of VPN v over the current VPN trees (empty = no route)
std::vector<int> Engine::VpnPath(size_t v) const
{
    const Vpn& V = vpns[v];
    int slot = vpnSlot[V.src];
    std::vector<int> p;
    if (slot < 0 || vpnPNe[slot][V.dst] < 0)
    {
        return p;
    }
    for (int x = V.dst; x != V.src; x = vpnPNe[slot][x])
    {
        p.push_back(x);
        if (p.size() > T.ne.size())
        {
            return {};
        }
    }
    p.push_back(V.src);
    std::reverse(p.begin(), p.end());
    return p;
}

void Engine::RouteVpns(int64_t t)
{
    if (vpns.empty())
    {
        return;
    }
    RouteFrom(vpnSrcs, vpnPLink, vpnPNe);
    if (!fVpnPath.is_open())
    {
        fVpnPath.open(cfg.outDir + "/vpn_paths.csv");
        fVpnPath << "t,vpn_id,path\n";
    }
    for (size_t v = 0; v < vpns.size(); ++v)
    {
        std::vector<int> p = VpnPath(v);
        std::string ps;
        for (size_t i = 0; i < p.size(); ++i)
        {
            ps += (i ? ";" : "") + std::to_string(T.ne[p[i]].id);
        }
        if (ps.empty())
        {
            ps = "none";
        }
        if (ps != vpnLastPath[v])
        {
            fVpnPath << Epoch(t) << ',' << vpns[v].id << ',' << ps << '\n';
            vpnLastPath[v] = ps;
        }
    }
}

double Engine::VpnDemand(size_t v, bool fwd, int64_t t)
{
    const Vpn& V = vpns[v];
    return V.share * DemandTotal(V.src, t, !fwd); // forward = the source's upstream, reverse = its downstream
}

void Engine::BuildVpnFlows(int64_t t)
{
    MakeVpnFlows(t, vflows, &vpnOffered);
}

// VPN flows of second t over the engine's VPN routes (adds the offered demand to *offered).
// realism v1 (0.3): also used by the orig_state private copy at high fidelity with offered = nullptr
void Engine::MakeVpnFlows(int64_t t, std::vector<FlowRec>& out, double* offered)
{
    out.clear();
    for (size_t v = 0; v < vpns.size(); ++v)
    {
        const Vpn& V = vpns[v];
        std::vector<int> path = VpnPath(v);
        for (int dir = 0; dir < 2; ++dir)
        {
            FlowRec f;
            f.site = V.src;
            f.down = dir == 1;
            f.demand = VpnDemand(v, dir == 0, t);
            if (offered)
            {
                *offered += f.demand;
            }
            bool ok = !path.empty() && !ov.neOff[V.src] && !ov.neOff[V.dst] && !ov.nePort[V.src] && !ov.nePort[V.dst] &&
                      !TgVpnCutAt(v, false); // [TG] C2 withdrawn
            if (!ok || f.demand <= 0)
            {
                f.demand = ok ? f.demand : 0;
                f.survEnd = 0;
                out.push_back(f);
                continue;
            }
            std::vector<int> np = path;
            if (dir == 1)
            {
                std::reverse(np.begin(), np.end());
            }
            double surv = TgVpnHoleAt(v, np[0]) ? 0.0 : 1.0 - ov.neLoss[np[0]]; // [TG] C2 black-hole at the PE
            for (size_t i = 0; i + 1 < np.size() && surv > 0; ++i)
            {
                int from = np[i], to = np[i + 1], l = -1;
                for (int k : T.ne[from].links)
                {
                    int y = T.lk[k].a == from ? T.lk[k].b : T.lk[k].a;
                    if (y == to && ls[k].routeUp && (l < 0 || T.lk[k].weight < T.lk[l].weight))
                    {
                        l = k;
                    }
                }
                if (l < 0)
                {
                    surv = 0;
                    break;
                }
                int d = T.lk[l].a == from ? 0 : 1;
                f.hops.push_back(l * 2 + d);
                f.survB.push_back(surv);
                surv *= (1.0 - ls[l].per[d]);
                if (ov.lkBlackhole[l])
                {
                    surv = 0;
                    break;
                }
                surv *= (1.0 - ov.neLoss[to]);
                if (TgVpnHoleAt(v, to))
                {
                    surv = 0; // [TG] C2: carried up to the PE, dropped there
                    break;
                }
            }
            f.survEnd = std::max(0.0, surv);
            out.push_back(f);
        }
    }
}

void Engine::BuildFlows(int64_t t)
{
    MakeFlows(t, parentLink, parentNe, flows, &offeredSum);
}

// service flows of second t over the routing pLink / pNe (adds the offered demand to *offered)
void Engine::MakeFlows(int64_t t, const std::vector<std::vector<int>>& pLink, const std::vector<std::vector<int>>& pNe,
                       std::vector<FlowRec>& out, double* offered)
{
    out.clear();
    for (size_t s = 0; s < T.ne.size(); ++s)
    {
        const Ne& n = T.ne[s];
        if (n.isCore || n.core < 0)
        {
            continue;
        }
        int core = n.core;
        int cs = coreSlot[core];
        for (int dn = 0; dn < 2; ++dn)
        {
            FlowRec f;
            f.site = static_cast<int>(s);
            f.down = dn == 0;
            f.demand = Demand(static_cast<int>(s), t, f.down);
            if (offered)
            {
                *offered += f.demand;
            }
            bool ok = cs >= 0 && pLink[cs][s] >= 0 && !ov.neOff[s] && !ov.neOff[core] && !ov.nePort[s] &&
                      !ov.nePort[core] && !ov.neOverlayCut[s];
            if (!ok || f.demand <= 0)
            {
                f.demand = ok ? f.demand : 0;
                f.survEnd = 0;
                out.push_back(f);
                continue;
            }
            // path as node list from core to site
            std::vector<int> nodesPath{static_cast<int>(s)};
            std::vector<int> linksPath;
            int x = static_cast<int>(s);
            while (x != core)
            {
                linksPath.push_back(pLink[cs][x]);
                x = pNe[cs][x];
                nodesPath.push_back(x);
            }
            std::reverse(nodesPath.begin(), nodesPath.end()); // core ... site
            std::reverse(linksPath.begin(), linksPath.end());
            if (!f.down)
            {
                std::reverse(nodesPath.begin(), nodesPath.end()); // site ... core
                std::reverse(linksPath.begin(), linksPath.end());
            }
            double surv = 1.0 - ov.neLoss[nodesPath[0]];
            for (size_t i = 0; i < linksPath.size() && surv > 0; ++i)
            {
                int l = linksPath[i];
                int from = nodesPath[i], to = nodesPath[i + 1];
                int d = T.lk[l].a == from ? 0 : 1;
                f.hops.push_back(l * 2 + d);
                f.survB.push_back(surv);
                surv *= (1.0 - ls[l].per[d]);
                if (ov.lkBlackhole[l])
                {
                    surv = 0;
                    break;
                }
                surv *= (1.0 - ov.neLoss[to]);
            }
            f.survEnd = std::max(0.0, surv);
            out.push_back(f);
        }
    }
}

void Engine::StepTrafficLow(int64_t t)
{
    if (routeDirty)
    {
        Recompute();
        RouteVpns(t);
        routeDirty = false;
    }
    BuildFlows(t);
    for (size_t l = 0; l < T.lk.size(); ++l)
    {
        ldCap[l * 2] = ls[l].cap[0];
        ldCap[l * 2 + 1] = ls[l].cap[1];
        ls[l].tput[0] = ls[l].tput[1] = 0;
    }
    if (vpns.empty())
    {
        MaxMin(flows, ldCap);
    }
    else
    {
        // core and VPN flows share the link capacities in one max-min allocation
        BuildVpnFlows(t);
        static std::vector<FlowRec> all;
        all = flows;
        all.insert(all.end(), vflows.begin(), vflows.end());
        MaxMin(all, ldCap);
        for (size_t i = 0; i < flows.size(); ++i)
        {
            flows[i].alloc = all[i].alloc;
        }
        for (size_t j = 0; j < vflows.size(); ++j)
        {
            FlowRec& f = vflows[j];
            f.alloc = all[flows.size() + j].alloc;
            for (size_t i = 0; i < f.hops.size(); ++i)
            {
                int ld = f.hops[i];
                ls[ld / 2].tput[ld % 2] += f.alloc * f.survB[i];
            }
            f.delivered = f.alloc * f.survEnd;
            vpnDelivered += f.delivered;
        }
    }
    for (auto& f : flows)
    {
        for (size_t i = 0; i < f.hops.size(); ++i)
        {
            int ld = f.hops[i];
            ls[ld / 2].tput[ld % 2] += f.alloc * f.survB[i];
        }
        f.delivered = f.alloc * f.survEnd;
        deliveredSum += f.delivered;
    }
    TfLowCounters(); // [TF] 9.1 / 9.2: reported Ethernet payload (the flows are not changed)
}

// ------------------------------------------------------------------------------------------
// orig_state export (--emitOrigState=1).  Files and columns are named below.  Times are UTC
// epoch seconds; 10-s windows are [t_end-10, t_end) with t_end a multiple of 10 s after the
// start (a trailing partial window is not written).
// ------------------------------------------------------------------------------------------
void Engine::OrigOpen()
{
    OrigState& o = orig;
    const std::string d = cfg.outDir + "/orig_state";
    MkDir(d);
    o.fNe.open(d + "/ne.csv");
    o.fNe << "t,ne_id,powered,gasp,mgmt_off,loss,sync,temp,uv,port,overlay_cut\n";
    o.fLk.open(d + "/link.csv");
    o.fLk << "t,link_id,route_up,blackhole,wired_down,route_down,cap_limit_ab_mbps,cap_limit_ba_mbps\n";
    o.fCd.open(d + "/cd_10s.csv");
    o.fCd << "t_end,link_id,carrier,rx_side,rx_ne,es_s,ses_s,es_runs,lof_s,lof_fade_s,rsl_min_dbm,rsl_t1_dbm,"
             "mse_max_db,mse_thr_db,unit_dead_s\n";
    o.fLd.open(d + "/ld_10s.csv");
    o.fLd << "t_end,link_id,dir,tx_ne,rx_ne,cap_min_mbps,air_min_mbps,planned_mbps,full_s,demand_max_mbps\n";
    o.fFlow.open(d + "/flow_10s.csv");
    o.fFlow << "t_end,site_id,dir,core_id,intended_avg_mbps,delivered_avg_mbps,zero_s,last_ok_tick,path_lds,"
               "lossy_nodes,drop_nodes,blackhole_links,full_lds\n";
    const size_t N = T.ne.size(), L = T.lk.size();
    o.ne.assign(N, OrigNeRow());
    o.lk.assign(L, OrigLinkRow());
    o.cd.assign(cd.size(), OrigCdAcc());
    o.ld.assign(2 * L, OrigLdAcc());
    o.ldFull.assign(2 * L, 0);
    o.ldDem.assign(2 * L, 0.0);
    o.ldLoad.assign(2 * L, 0.0);
    o.flow.assign(2 * N, OrigFlowAcc());
    o.parentLink.assign(T.cores.size(), std::vector<int>(N, -1));
    o.parentNe.assign(T.cores.size(), std::vector<int>(N, -1));
    o.ldCap.assign(2 * L, 0.0);
}

// called at the end of Step(t), after the traffic step; `routeChanged` = routeDirty as StepLinks
// left it this second (the high-fidelity packet layer clears it before this call)
void Engine::OrigStep(int64_t t, bool routeChanged)
{
    OrigState& o = orig;
    const int64_t e = Epoch(t);
    const size_t N = T.ne.size(), L = T.lk.size();
    // ---- ne.csv, change-only (one row per NE at t = 0)
    for (size_t n = 0; n < N; ++n)
    {
        OrigNeRow r;
        r.valid = true;
        r.powered = ov.neOff[n] ? 0 : 1;
        r.gasp = ov.neGasp[n] ? 1 : 0;
        r.mgmt = ov.neMgmtOff[n] ? 1 : 0;
        r.sync = ov.neSync[n] ? 1 : 0;
        r.temp = ov.neTemp[n] ? 1 : 0;
        r.uv = ov.neUV[n] ? 1 : 0;
        r.port = ov.nePort[n] ? 1 : 0;
        r.cut = ov.neOverlayCut[n] ? 1 : 0;
        r.loss = ov.neLoss[n];
        const OrigNeRow& p = o.ne[n];
        if (p.valid && p.powered == r.powered && p.gasp == r.gasp && p.mgmt == r.mgmt && p.sync == r.sync &&
            p.temp == r.temp && p.uv == r.uv && p.port == r.port && p.cut == r.cut && p.loss == r.loss)
        {
            continue;
        }
        o.fNe << e << ',' << T.ne[n].id << ',' << int(r.powered) << ',' << int(r.gasp) << ',' << int(r.mgmt) << ','
              << Fmt(r.loss, 6) << ',' << int(r.sync) << ',' << int(r.temp) << ',' << int(r.uv) << ',' << int(r.port)
              << ',' << int(r.cut) << '\n';
        o.ne[n] = r;
    }
    // ---- link.csv, change-only
    for (size_t l = 0; l < L; ++l)
    {
        OrigLinkRow r;
        r.valid = true;
        r.routeUp = ls[l].routeUp ? 1 : 0;
        r.hole = ov.lkBlackhole[l] ? 1 : 0;
        r.wired = ov.lkWiredDown[l] ? 1 : 0;
        r.routeDown = ov.lkRouteDown[l] ? 1 : 0;
        r.limAB = ov.capLimit[l * 2];
        r.limBA = ov.capLimit[l * 2 + 1];
        const OrigLinkRow& p = o.lk[l];
        if (p.valid && p.routeUp == r.routeUp && p.hole == r.hole && p.wired == r.wired && p.routeDown == r.routeDown &&
            p.limAB == r.limAB && p.limBA == r.limBA)
        {
            continue;
        }
        o.fLk << e << ',' << T.lk[l].id << ',' << int(r.routeUp) << ',' << int(r.hole) << ',' << int(r.wired) << ','
              << int(r.routeDown) << ',' << (r.limAB < 1e17 ? Fmt(r.limAB, 3) : "") << ','
              << (r.limBA < 1e17 ? Fmt(r.limBA, 3) : "") << '\n';
        o.lk[l] = r;
    }
    // ---- carrier-directions: G.826 / LOF state of the second (receiving NE powered)
    for (size_t i = 0; i < cd.size(); ++i)
    {
        const CD& c = cd[i];
        OrigCdAcc& a = o.cd[i];
        if (ov.neOff[c.rxNe])
        {
            a.prevEs = false;
            continue;
        }
        a.es += c.es ? 1 : 0;
        a.ses += c.ses ? 1 : 0;
        a.runs += (c.es && !a.prevEs) ? 1 : 0;
        a.prevEs = c.es;
        a.lof += c.lof ? 1 : 0;
        a.lofFade += c.lofFade ? 1 : 0;
        a.dead += ov.cdRxDead[i] ? 1 : 0;
        if (!std::isnan(c.rsl))
        {
            a.rslMin = std::min(a.rslMin, c.rsl);
        }
        a.mseMax = std::max(a.mseMax, c.mse);
    }
    // ---- traffic: the engine's fluid solution (low fidelity), or a private copy computed from
    //      the same state (high fidelity, where HighNet::ApplySecond replaces StepTrafficLow)
    const std::vector<FlowRec>* F = &flows;
    const std::vector<FlowRec>* VF = &vflows; // VPN flows (realism v1, 0.5); empty under --legacy=1
    const std::vector<std::vector<int>>* PL = &parentLink;
    const std::vector<std::vector<int>>* PN = &parentNe;
    if (high)
    {
        if (routeChanged || t == 0)
        {
            Route(o.parentLink, o.parentNe);
        }
        MakeFlows(t, o.parentLink, o.parentNe, o.flows, nullptr);
        for (size_t l = 0; l < L; ++l)
        {
            o.ldCap[l * 2] = ls[l].cap[0];
            o.ldCap[l * 2 + 1] = ls[l].cap[1];
        }
        if (!cfg.legacy && !vpns.empty())
        {
            // realism v1 (0.3): StepTrafficLow allocates core and VPN flows in ONE max-min, and the low-
            // fidelity export reads the core allocations from it.  The private copy did core flows only,
            // so orig_state/ (and the original-code alarms) depended on the fidelity.  Build the VPN
            // flows over the engine's VPN routes (vpnOffered and the packet layer are not touched), run
            // the same joint max-min (core first), then take the core allocations back.
            MakeVpnFlows(t, o.vflows, nullptr);
            o.all = o.flows;
            o.all.insert(o.all.end(), o.vflows.begin(), o.vflows.end());
            MaxMin(o.all, o.ldCap);
            for (size_t i = 0; i < o.flows.size(); ++i)
            {
                o.flows[i].alloc = o.all[i].alloc;
            }
            for (size_t j = 0; j < o.vflows.size(); ++j)
            {
                FlowRec& f = o.vflows[j];
                f.alloc = o.all[o.flows.size() + j].alloc;
                f.delivered = f.alloc * f.survEnd;
            }
        }
        else
        {
            o.vflows.clear();
            MaxMin(o.flows, o.ldCap);
        }
        for (auto& f : o.flows)
        {
            f.delivered = f.alloc * f.survEnd;
        }
        F = &o.flows;
        VF = &o.vflows;
        PL = &o.parentLink;
        PN = &o.parentNe;
    }
    // link-direction full: allocated load >= 99 % of the capacity and routed demand above it
    std::fill(o.ldDem.begin(), o.ldDem.end(), 0.0);
    std::fill(o.ldLoad.begin(), o.ldLoad.end(), 0.0);
    for (const auto& f : *F)
    {
        for (int ld : f.hops)
        {
            o.ldDem[ld] += f.demand;
            o.ldLoad[ld] += f.alloc;
        }
    }
    if (!cfg.legacy)
    {
        // realism v1 (0.5): VPN flows share the hops (vpnShare 0.1), so a hop saturated by core + VPN
        // traffic read "not full" whenever VPN flows took more than 1 % of it.  Count their demand and
        // load too, at both fidelities (the same joint allocation, see 0.3).
        for (const auto& f : *VF)
        {
            for (int ld : f.hops)
            {
                o.ldDem[ld] += f.demand;
                o.ldLoad[ld] += f.alloc;
            }
        }
    }
    for (size_t ld = 0; ld < 2 * L; ++ld)
    {
        const LinkSt& s = ls[ld / 2];
        double cap = s.cap[ld % 2];
        bool full = cap > 0 && o.ldLoad[ld] >= 0.99 * cap && o.ldDem[ld] > cap;
        o.ldFull[ld] = full ? 1 : 0;
        OrigLdAcc& a = o.ld[ld];
        a.full += full ? 1 : 0;
        a.capMin = std::min(a.capMin, cap);
        a.airMin = std::min(a.airMin, s.air[ld % 2]);
        a.demMax = std::max(a.demMax, o.ldDem[ld]);
    }
    // service flows: intended demand (before the gate; 0 while the site is dark), delivery and the
    // full routed path (BuildFlows cuts its hop list at a black hole or a dropping node)
    for (const auto& f : *F)
    {
        OrigFlowAcc& a = o.flow[f.site * 2 + (f.down ? 0 : 1)];
        a.site = f.site;
        a.down = f.down;
        bool powered = !ov.neOff[f.site];
        double intended = powered ? Demand(f.site, t, f.down) : 0.0;
        a.intended += intended;
        a.delivered += f.delivered;
        a.zero += (intended > 0 && f.delivered <= 0) ? 1 : 0;
        a.anyOk = a.anyOk || f.delivered > 0;
        a.anyPowered = a.anyPowered || powered;
        if (f.demand <= 0)
        {
            continue; // not routed (no route, gated, dark end) or no demand
        }
        const int site = f.site, core = T.ne[site].core, cs = coreSlot[core];
        o.nodes.assign(1, site);
        o.links.clear();
        for (int x = site; x != core; x = (*PN)[cs][x])
        {
            o.links.push_back((*PL)[cs][x]);
            o.nodes.push_back((*PN)[cs][x]);
        }
        if (f.down)
        {
            std::reverse(o.nodes.begin(), o.nodes.end()); // core ... site
            std::reverse(o.links.begin(), o.links.end());
        }
        for (size_t i = 0; i < o.links.size(); ++i)
        {
            int l = o.links[i];
            int ld = l * 2 + (T.lk[l].a == o.nodes[i] ? 0 : 1);
            a.path.Add(ld);
            if (ov.lkBlackhole[l])
            {
                a.hole.Add(l);
            }
            if (o.ldFull[ld])
            {
                a.full.Add(ld);
            }
        }
        for (int x : o.nodes)
        {
            if (ov.neLoss[x] >= 1)
            {
                a.drop.Add(x);
            }
            else if (ov.neLoss[x] > 0)
            {
                a.lossy.Add(x);
            }
        }
    }
    if (t % 10 != 9)
    {
        return;
    }
    // ---- end of a 10-s window: sparse rows, then reset
    const int64_t tEnd = Epoch(t + 1);
    for (size_t i = 0; i < cd.size(); ++i)
    {
        OrigCdAcc& a = o.cd[i];
        if (a.es + a.lof + a.dead > 0)
        {
            const CD& c = cd[i];
            o.fCd << tEnd << ',' << T.lk[c.link].id << ',' << (c.car + 1) << ',' << (c.dir == 1 ? 'A' : 'Z') << ','
                  << T.ne[c.rxNe].id << ',' << a.es << ',' << a.ses << ',' << a.runs << ',' << a.lof << ',' << a.lofFade
                  << ',' << (a.rslMin < 1e8 ? Fmt(a.rslMin, 0) : "") << ',' << Fmt(c.t1, 3) << ','
                  << (a.mseMax > -1e8 ? Fmt(a.mseMax, 3) : "") << ',' << Fmt(c.mseThr, 3) << ',' << a.dead << '\n';
        }
        bool prevEs = a.prevEs;
        a = OrigCdAcc();
        a.prevEs = prevEs;
    }
    for (size_t ld = 0; ld < 2 * L; ++ld)
    {
        OrigLdAcc& a = o.ld[ld];
        if (a.full > 0)
        {
            const Lk& K = T.lk[ld / 2];
            bool ab = ld % 2 == 0;
            o.fLd << tEnd << ',' << K.id << ',' << (ab ? "ab" : "ba") << ',' << T.ne[ab ? K.a : K.b].id << ','
                  << T.ne[ab ? K.b : K.a].id << ',' << Fmt(a.capMin, 3) << ',' << Fmt(a.airMin, 3) << ','
                  << Fmt(K.capMbps, 3) << ',' << a.full << ',' << Fmt(a.demMax, 3) << '\n';
        }
        a = OrigLdAcc();
    }
    // element lists: the elements crossed for >= 5 s of the window, ';'-separated
    auto ldName = [&](int ld) { return T.lk[ld / 2].id + (ld % 2 == 0 ? ":ab" : ":ba"); };
    auto neName = [&](int n) { return std::to_string(T.ne[n].id); };
    auto lkName = [&](int l) { return T.lk[l].id; };
    auto list = [](const OrigCount& c, const std::function<std::string(int)>& name) {
        std::string s;
        for (const auto& p : c.v)
        {
            if (p.second >= 5)
            {
                s += (s.empty() ? "" : ";") + name(p.first);
            }
        }
        return s;
    };
    for (auto& a : o.flow)
    {
        if (a.site < 0)
        {
            continue;
        }
        if (a.anyOk)
        {
            a.lastOk = tEnd;
        }
        std::string path = list(a.path, ldName), lossy = list(a.lossy, neName), drop = list(a.drop, neName),
                    hole = list(a.hole, lkName), full = list(a.full, ldName);
        // a row whenever the window is not plainly normal; no row = delivered at least once (a powered
        // site's flow) with no marker and an unchanged path
        bool write = a.zero > 0 || a.delivered < 0.999 * a.intended || !lossy.empty() || !drop.empty() ||
                     !hole.empty() || !full.empty() || path != a.lastPath || (a.anyPowered && !a.anyOk);
        if (write)
        {
            o.fFlow << tEnd << ',' << T.ne[a.site].id << ',' << (a.down ? "down" : "up") << ','
                    << T.ne[T.ne[a.site].core].id << ',' << Fmt(a.intended / 10.0, 3) << ','
                    << Fmt(a.delivered / 10.0, 3) << ',' << a.zero << ','
                    << (a.lastOk >= 0 ? std::to_string(a.lastOk) : "") << ',' << path << ',' << lossy << ',' << drop
                    << ',' << hole << ',' << full << '\n';
            a.lastPath = path;
        }
        a.intended = a.delivered = 0;
        a.zero = 0;
        a.anyOk = a.anyPowered = false;
        a.path.v.clear();
        a.lossy.v.clear();
        a.drop.v.clear();
        a.hole.v.clear();
        a.full.v.clear();
    }
}

// realism v1 (0.6): trailing-window throughput of link-direction ld at high fidelity.  With rateScale
// 1000 a 1 Mbit/s hop sends one 1430-B packet every ~11 s, so a per-second byte count reads 0 or a burst
// clamped to the capacity (R-4's capped hop: AU 8.7 % and OTU 79 s instead of 100 % and 900 s).  The
// window w = max(1 s, 3 packet times at the device rate HighNet sets) holds several packets; on hops
// above ~35 Mbit/s (rateScale 1000) w = 1 s, i.e. the per-second reading is unchanged.
double Engine::EthWindow(int ld, double raw, double cap)
{
    const double rs = std::max(1.0, cfg.rateScale);
    const double bits = (static_cast<double>(std::max<uint32_t>(64, cfg.pktSize)) + 54.0) * 8.0; // TCP segment on the wire
    if (ethWinLen == 0)
    {
        ethWinLen = std::max(2, std::min(3600, static_cast<int>(std::ceil(3.0 * bits / 1000.0)) + 1));
        ethWin.assign(T.lk.size() * 2 * static_cast<size_t>(ethWinLen), 0.0);
        ethWinPos.assign(T.lk.size() * 2, 0);
        ethWinN.assign(T.lk.size() * 2, 0);
    }
    const int W = ethWinLen;
    double* b = &ethWin[static_cast<size_t>(ld) * static_cast<size_t>(W)];
    int& pos = ethWinPos[ld];
    b[pos] = raw;
    pos = (pos + 1) % W;
    ethWinN[ld] = std::min(W, ethWinN[ld] + 1);
    const double bps = std::max(1000.0, cap * 1e6 / rs); // = HighNet::ApplySecond's DataRate
    int w = static_cast<int>(std::ceil(3.0 * bits / bps - 1e-9));
    w = std::max(w, static_cast<int>(std::lround(tf.peakWin))); // [TF] 7.5: one peak window (eth.peak_window_s)
    w = std::max(1, std::min(w, std::min(W, ethWinN[ld])));
    double s = 0;
    for (int k = 1; k <= w; ++k)
    {
        s += b[(pos - k + W) % W];
    }
    return s / w;
}

void Engine::AccumulateEth(int64_t t, int slot)
{
    // realism v1 (0.6): high fidelity reads each second through the trailing window (EthWindow), clamps it
    // to the capacity, and WriteBin takes the bin average from the bin's bytes clamped to the bin capacity
    const bool win = high && !cfg.legacy;
    for (size_t l = 0; l < T.lk.size(); ++l)
    {
        const Lk& L = T.lk[l];
        for (int d = 0; d < 2; ++d)
        {
            int ne = d == 0 ? L.a : L.b;
            const double raw = TfRaw(static_cast<int>(l), d, ls[l].tput[d]); // [TF] 9.1 / 9.2
            const double est = win ? EthWindow(static_cast<int>(l) * 2 + d, raw, ls[l].cap[d]) : raw;
            if (ov.neOff[ne])
            {
                continue;
            }
            double cap = ls[l].cap[d], tp = win ? std::min(est, std::max(0.0, cap)) : std::min(raw, cap > 0 ? cap : raw);
            double util = cap > 0 ? std::min(100.0, 100.0 * tp / cap) : 0.0;
            EthAcc& E = ls[l].acc[slot][d];
            ++E.n;
            if (win)
            {
                E.rawSum += raw;
            }
            E.capPeak = std::max(E.capPeak, cap);
            E.capSum += cap;
            E.capMin = std::min(E.capMin, cap);
            double planned = L.capMbps;
            if (planned > 0 && tp >= C.tputThresholdPct / 100.0 * planned)
            {
                ++E.tputEx;
            }
            if (planned > 0 && cap < C.capThresholdPct / 100.0 * planned)
            {
                ++E.capEx;
            }
            E.tputPeak = std::max(E.tputPeak, tp);
            E.tputSum += tp;
            E.utilPeak = std::max(E.utilPeak, util);
            E.utilSum += util;
            if (util >= C.utilThresholdPct)
            {
                ++E.utilEx;
            }
            if (cfg.emit1s)
            {
                fDbgEth << Epoch(t) << ',' << L.id << ',' << (d == 0 ? 'A' : 'Z') << ',' << Fmt(cap, 3) << ','
                        << Fmt(tp, 3) << '\n';
            }
        }
    }
}

static int64_t g_rowsRadio = 0, g_rowsEth = 0;

void Engine::WriteBin(int bin)
{
    int slot = bin % 2;
    if (tb33)
    {
        TbFixBin(slot); // [TB] 3.3
    }
    int64_t tEnd = Epoch(static_cast<int64_t>(bin + 1) * 900);
    for (size_t l = 0; l < T.lk.size(); ++l)
    {
        const Lk& L = T.lk[l];
        for (int k = 0; k < L.nCar; ++k)
        {
            for (int side = 0; side < 2; ++side)
            {
                int ne = side == 0 ? L.a : L.b;
                if (ns[ne].powered[slot] == 0 || ns[ne].gap[slot])
                {
                    continue;
                }
                const RadioAcc& R = TfRadio(cd[CdIndex(static_cast<int>(l), k, side == 0 ? 1 : 0)].acc[slot],
                                            static_cast<int>(l), k, side, bin); // [TF] 7.6 standing outages
                const RadioAcc& X = cd[CdIndex(static_cast<int>(l), k, side == 0 ? 0 : 1)].acc[slot];
                bool rx = R.anyRx;
                fRadio << L.id << ',' << (k + 1) << ',' << (side == 0 ? 'A' : 'Z') << ',' << tEnd << ','
                       << (rx && R.rslMin < 1e8 ? Fmt(R.rslMin, 0) : "") << ','
                       << (rx && R.rslMax > -1e8 ? Fmt(R.rslMax, 0) : "") << ','
                       << (X.anyTx ? Fmt(X.tslMin, 0) : "") << ',' << (X.anyTx ? Fmt(X.tslMax, 0) : "") << ','
                       << (rx ? Fmt(R.mseMin, 2) : "") << ',' << (rx ? Fmt(R.mseMax, 2) : "") << ','
                       << (rx && L.xpic ? Fmt(R.xpiMin, 1) : "") << ',' << (rx && L.xpic ? Fmt(R.xpiMax, 1) : "") << ','
                       << (rx ? std::to_string(R.profMin) : "") << ',' << (rx ? std::to_string(R.profMax) : "") << ','
                       << (rx ? Fmt(R.brMin, 3) : "") << ',' << (rx ? Fmt(R.brMax, 3) : "") << ',' << R.es << ','
                       << R.ses << ',' << R.uas << ',' << static_cast<long long>(std::llround(R.bbe)) << ','
                       << R.rslEx << ',' << X.tslEx << ',' << R.mseEx << ',' << (L.xpic ? std::to_string(R.xpiEx) : "")
                       << ',' << R.rsl2Ex;
                if (!cfg.legacy)
                {
                    fRadio << ',' << Incomplete(static_cast<int>(l), k + 1, side, bin); // Phase 1 7.2
                }
                fRadio << '\n';
                ++g_rowsRadio;
            }
        }
        for (int side = 0; side < 2; ++side)
        {
            int ne = side == 0 ? L.a : L.b;
            const EthAcc& E = ls[l].acc[slot][side];
            if (ns[ne].powered[slot] == 0 || ns[ne].gap[slot] || E.n == 0)
            {
                continue;
            }
            // util_avg relative to the bin's minimum air capacity (real AU = 100*AT/MIN_BT)
            double tAvg = E.tputSum / E.n, cAvg = E.capSum / E.n;
            if (high && !cfg.legacy)
            {
                tAvg = std::min(E.rawSum, E.capSum) / E.n; // realism v1 (0.6): bin bytes clamped to the bin capacity
            }
            double uAvg = E.capMin > 0 ? std::min(100.0, 100.0 * tAvg / E.capMin)
                                       : (cAvg > 0 ? std::min(100.0, 100.0 * tAvg / cAvg) : 0.0);
            // [TF] 7.5 low-fidelity peak by rate / 7.6 frozen counters (no change when both are off)
            double cPk = E.capPeak, tPk = E.tputPeak, uPk = std::max(E.utilPeak, uAvg);
            int uEx = E.utilEx, tEx = E.tputEx, cEx = E.capEx;
            TfEthRow(static_cast<int>(l), side, bin, E, cPk, cAvg, tPk, tAvg, uPk, uAvg, uEx, tEx, cEx);
            fEth << L.id << ',' << (side == 0 ? 'A' : 'Z') << ',' << tEnd << ',' << Fmt(cPk, 3) << ','
                 << Fmt(cAvg, 3) << ',' << Fmt(tPk, 3) << ',' << Fmt(tAvg, 3) << ','
                 << Fmt(uPk, 2) << ',' << Fmt(uAvg, 2) << ',' << uEx << ',' << tEx
                 << ',' << cEx;
            if (!cfg.legacy)
            {
                fEth << ',' << Incomplete(static_cast<int>(l), 0, side, bin); // Phase 1 7.2
            }
            fEth << '\n';
            ++g_rowsEth;
        }
    }
    for (auto& c : cd)
    {
        c.acc[slot].Reset();
    }
    for (auto& s : ls)
    {
        s.acc[slot][0].Reset();
        s.acc[slot][1].Reset();
    }
    for (auto& s : ns)
    {
        s.powered[slot] = 0;
    }
    lastWritten = bin;
}

// ==========================================================================================
// [TF] track TF (realism v2): Ethernet and fidelity alignment
//   7.4  Ethernet traffic level and idle ports per population: a share of sites is idle (a low POSITIVE
//        demand that the writer rounds to 0 Mbit/s, never zero demand) and the busy sites' level spreads
//   7.5  low fidelity: PT/PU from the population's peak/mean, which falls with the rate (reported counters
//        only); one peak window (eth.peak_window_s) for both fidelities
//   9.1  one byte definition at both fidelities: payload x (payload + Ethernet/IP/L4 headers) / payload plus
//        the TCP ACK bytes of the reverse payload (high counts payload, not the bytes on the PPP wire)
//   9.2  TCP: high = no default FqCoDel root queue, device queues sized in time, RTO for scaled time;
//        low = a TCP response (back-off and recovery) applied to the Ethernet counters only
//   7.6  labelled artefact classes: frozen Ethernet counters, standing non-propagation outages (PM only),
//        never on a scenario's footprint or the path of its targets
//   6.10 demand sized on the routed (min-hop) paths, not on the DCN tree
// Every step is behind RealismOn("<id>") (off under --legacy=1); new draws use RK_TF_* (hash, no stream shift).
// ==========================================================================================
static double TfU(uint64_t h)
{
    return static_cast<double>(h >> 11) * (1.0 / 9007199254740992.0);
}

// ratio of one table row at quantile u: (0, 1) .. (q_i, r_i) .. (1, 1.25 r_last) [tails ASM]
static double TfRowAt(const std::vector<double>& q, const std::vector<double>& r, double u)
{
    if (q.empty() || r.size() != q.size())
    {
        return 1.0;
    }
    if (u <= q[0])
    {
        return 1.0 + (r[0] - 1.0) * (q[0] > 0 ? u / q[0] : 1.0);
    }
    for (size_t i = 0; i + 1 < q.size(); ++i)
    {
        if (u <= q[i + 1])
        {
            const double w = (u - q[i]) / std::max(1e-12, q[i + 1] - q[i]);
            return r[i] + w * (r[i + 1] - r[i]);
        }
    }
    const double qe = q.back(), re = r.back();
    return re * (1.0 + 0.25 * std::min(1.0, (u - qe) / std::max(1e-12, 1.0 - qe)));
}

static double TfRatioAt(const TfState& tf, double rate, double u)
{
    const size_t R = tf.prRate.size();
    if (R == 0)
    {
        return 1.0;
    }
    if (rate <= tf.prRate[0])
    {
        return std::max(1.0, TfRowAt(tf.prQ, tf.prRatio[0], u));
    }
    if (rate >= tf.prRate[R - 1])
    {
        return std::max(1.0, TfRowAt(tf.prQ, tf.prRatio[R - 1], u));
    }
    size_t k = 0;
    while (k + 2 < R && rate >= tf.prRate[k + 1])
    {
        ++k;
    }
    const double w = (std::log(rate) - std::log(tf.prRate[k])) / (std::log(tf.prRate[k + 1]) - std::log(tf.prRate[k]));
    const double a = std::max(1.0, TfRowAt(tf.prQ, tf.prRatio[k], u)), b = std::max(1.0, TfRowAt(tf.prQ, tf.prRatio[k + 1], u));
    return std::exp((1 - w) * std::log(a) + w * std::log(b));
}

// high fidelity (9.1): payload of one packet leaving a device (PPP / IPv4 / TCP or UDP headers removed)
static void TfCountPay(TfPay* c, ns3::Ptr<const ns3::Packet> p)
{
    ns3::Ptr<ns3::Packet> q = p->Copy();
    ns3::PppHeader ppp;
    if (q->RemoveHeader(ppp) == 0 || ppp.GetProtocol() != 0x0021)
    {
        return;
    }
    ns3::Ipv4Header ip;
    if (q->RemoveHeader(ip) == 0)
    {
        return;
    }
    const uint32_t len = ip.GetPayloadSize();
    if (ip.GetProtocol() == 6)
    {
        ns3::TcpHeader th;
        q->PeekHeader(th);
        const uint32_t h = th.GetSerializedSize();
        c->tcp += len > h ? len - h : 0;
    }
    else if (ip.GetProtocol() == 17)
    {
        c->udp += len > 8 ? len - 8 : 0;
    }
}

void Engine::TfResolve()
{
    if (tf.resolved)
    {
        return;
    }
    tf.resolved = true;
    if (cfg.legacy)
    {
        return; // every step off; no calibration record (legacy manifest unchanged)
    }
    tf.on74 = RealismOn("7.4");
    tf.on75 = RealismOn("7.5");
    tf.on91 = RealismOn("9.1");
    tf.on92 = RealismOn("9.2");
    tf.on76 = RealismOn("7.6");
    tf.on610 = RealismOn("6.10");
    const size_t N = T.ne.size(), L = T.lk.size();
    if (tf.on74)
    {
        tf.idleShare = std::min(0.95, std::max(0.0, C.Num("eth.idle_site_share", 0.85,
            "[DATA] TF fit: idle-site share at a topology without idle ports of its own; Network A: zero-traffic ports 0.41, idle bins among ports with traffic 0.31")));
        tf.idleLo = std::max(1e-3, C.Num("eth.idle_site_mbps_lo", 0.02,
            "[INF] idle site level, log-uniform from lo (never zero: a 3-decimal intended rate stays > 0)"));
        tf.idleHi = std::max(tf.idleLo, C.Num("eth.idle_site_mbps_hi", 0.3,
            "[DATA] TF fit: idle site level up to hi (grid 0.075-2.5); real Network A mean AT per port p40 0, p45 0.01, "
            "p50 0.095, p60 1.1 Mbit/s (ports that read 0 in every bin, and nearly idle ports with an occasional 1)"));
        tf.idleTarget = std::min(0.95, std::max(0.0, C.Num("eth.idle_port_target", 0.41,
            "[DATA] Network A: share of Ethernet ports with AT = 0 in every bin of the week")));
        tf.capUtil = std::max(0.0, C.Num("eth.level_cap_util", 0.7,
            "[INF] capacity planning: the level spread never runs a link-direction above 70 % of its capacity at the daily "
            "peak (Network A: OTU never > 0); 0 turns the cap off"));
        tf.capPeak = std::max(1.0, C.Num("eth.level_cap_peak_factor", 2.0,
            "[ASM] in-hour peak of a link's demand over its hourly mean (fast noise and slow drift)"));
        tf.levelSd = std::max(0.0, C.Num("eth.level_logsd", 2.0,
            "[DATA] TF fit: log-sd of the busy sites' traffic level (Network A, mean AT per port p50-p90)"));
    }
    if (tf.on75)
    {
        tf.prRho = std::min(0.999, std::max(0.0, C.Num("eth.peak_ratio_rho", 0.9,
            "[INF] per-port persistence of the PT/AT rank: lag-1 corr of log(PT/AT) 0.92 (Network A)")));
        tf.peakWin = std::max(1.0, C.Num("eth.peak_window_s", 1.0, "[ASM] Insight PT/PU sampling window"));
        const JVal* t = C.Find("eth.peak_ratio_by_rate");
        bool ok = false;
        if (t && t->t == JVal::OBJ && t->Get("rate_mbps") && t->Get("q") && t->Get("ratio"))
        {
            const JVal* rr = t->Get("rate_mbps");
            const JVal* qq = t->Get("q");
            const JVal* xx = t->Get("ratio");
            if (rr->t == JVal::ARR && qq->t == JVal::ARR && xx->t == JVal::ARR && xx->a.size() == rr->a.size() && !rr->a.empty())
            {
                ok = true;
                for (const auto& v : rr->a)
                {
                    tf.prRate.push_back(std::max(1e-3, v.Num()));
                }
                for (const auto& v : qq->a)
                {
                    tf.prQ.push_back(v.Num());
                }
                for (const auto& row : xx->a)
                {
                    std::vector<double> r;
                    for (const auto& v : row.a)
                    {
                        r.push_back(std::max(1.0, v.Num()));
                    }
                    ok = ok && r.size() == tf.prQ.size();
                    tf.prRatio.push_back(r);
                }
            }
        }
        if (ok)
        {
            C.Rec("eth.peak_ratio_by_rate", "calib", "", "[table " + std::to_string(tf.prRate.size()) + "x" + std::to_string(tf.prQ.size()) + "]");
        }
        else
        {
            tf.prRate = {1.0, 2.0, 3.5, 7.0, 17.0, 55.0, 170.0};
            tf.prQ = {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95};
            tf.prRatio = {{2.0, 5.0, 10.0, 17.0, 28.0, 42.0, 56.0},   {1.5, 2.0, 5.0, 10.0, 16.5, 25.0, 35.0},
                          {1.25, 1.33, 2.5, 6.25, 11.0, 17.5, 23.0},  {1.14, 1.22, 1.78, 4.29, 8.43, 12.2, 14.8},
                          {1.05, 1.07, 1.25, 3.37, 5.18, 6.88, 8.08}, {1.05, 1.16, 1.64, 2.4, 3.07, 3.67, 4.06},
                          {1.01, 1.01, 1.01, 1.07, 1.48, 1.84, 2.03}};
            C.Rec("eth.peak_ratio_by_rate", "fallback",
                  "[DATA] TF fit: Network A PT/AT quantiles by AT band", "[table 7x7]");
        }
    }
    if (tf.on91)
    {
        tf.l2Bytes = C.Num("eth.l2_overhead_bytes", 18, "[ASM] Ethernet header 14 + FCS 4 per frame, no VLAN tag, no preamble");
        tf.ackEvery = std::max(1.0, C.Num("eth.ack_every_segments", 2, "[INF] delayed ACK: one ACK per 2 segments (RFC 1122; ns-3 DelAckCount 2)"));
        const double p = static_cast<double>(std::max<uint32_t>(64, cfg.pktSize));
        tf.fT = (p + 32 + 20 + tf.l2Bytes) / p; // TCP 20 + timestamp option 12 (ns-3 default on), IPv4 20
        tf.fU = (p + 8 + 20 + tf.l2Bytes) / p;  // UDP 8, IPv4 20
        tf.fAck = (32 + 20 + tf.l2Bytes) / (tf.ackEvery * p);
    }
    if (tf.on92)
    {
        tf.beta = std::min(1.0, std::max(0.0, C.Num("eth.tcp_loss_backoff", 0.12,
            "[DATA] TF fit: share of the remaining TCP throughput lost per second with loss on the path (with tau)")));
        tf.lossRef = std::min(1.0, std::max(1e-4, C.Num("eth.tcp_loss_ref", 0.1,
            "[ASM] INT fix of 9.2 low: the TCP deficit ceiling is min(1, sqrt(p / tcp_loss_ref)) at path loss p")));
        tf.tau = std::max(1.0, C.Num("eth.tcp_recovery_tau_s", 400,
            "[DATA] TF fit (BASE runs): throughput / baseline 0.965 at ES 1-9, 0.803 at ES "
            "10-99 against real Network E Rx 0.951 / 0.740"));
        tf.qMs = std::max(0.1, C.Num("model.hifi_queue_ms", 20, "[ASM] high fidelity: device queue = 20 ms of the planned capacity"));
        tf.qMin = static_cast<int>(std::max(2.0, C.Num("model.hifi_queue_min_pkts", 8, "[ASM] high fidelity: queue floor (packets)")));
    }
    tf.decay = std::exp(-1.0 / tf.tau);
    if (tf.on76)
    {
        tf.frozenShare = std::min(1.0, std::max(0.0, C.Num("eth.frozen_port_share", 0.0,
            "[DATA] TF scan: Network A: non-zero constant Ethernet series 0-0.13 % of ports")));
        tf.standShare = std::min(1.0, std::max(0.0, C.Num("radio.standing_outage_share", 0.0081,
            "[DATA] TF scan: Network A: share of carrier-ends with UAS = 900 in >= 50 % of bins")));
        tf.standBinShare = std::min(1.0, std::max(0.5, C.Num("radio.standing_outage_bin_share", 0.97,
            "[DATA] TF scan: Network A: median share of UAS = 900 bins of a standing carrier-end 0.93-0.99")));
    }
    tf.payT.assign(2 * L, 0.0);
    tf.payU.assign(2 * L, 0.0);
    tf.hiPay[0].assign(L, TfPay());
    tf.hiPay[1].assign(L, TfPay());
    // static min-hop routes from every core (all links up at t = 0): same weights and tie rule as the engine
    tf.coreIdx.assign(N, -1);
    for (size_t c = 0; c < T.cores.size(); ++c)
    {
        tf.coreIdx[T.cores[c]] = static_cast<int>(c);
    }
    tf.pl.assign(T.cores.size(), std::vector<int>(N, -1));
    tf.pn.assign(T.cores.size(), std::vector<int>(N, -1));
    RouteFrom(T.cores, tf.pl, tf.pn);
}

// TCP or UDP for a flow: the same hash and share as HighNet::UseTcp (core flow: (site, 0 down / 1 up);
// VPN v: (1000000 + v, 0 forward / 1 reverse))
bool Engine::TfTcp(uint64_t a, uint64_t b) const
{
    if (cfg.legacy || cfg.tcpShare <= 0)
    {
        return false;
    }
    const double u = static_cast<double>(HashSeed(cfg.seed, RK_VPN, 1000 + a, b) % 1000000ULL) / 1e6;
    return u < cfg.tcpShare;
}

// 7.4 / 6.10, called at the end of InitDemand's level rescale: the same per-site draws (rngDemand untouched)
void Engine::TfDemand()
{
    TfResolve();
    if (!tf.on74 && !tf.on610)
    {
        return;
    }
    const size_t N = T.ne.size(), L = T.lk.size();
    std::vector<double> tot(N, 0.0), idleLv(N, 0.0);
    for (size_t i = 0; i < N; ++i)
    {
        if (!T.ne[i].isCore)
        {
            tot[i] = (ns[i].baseDown + ns[i].baseUp) / std::max(1e-12, demandScale); // util x capAcc / subtree
        }
    }
    // site -> its routed path to its core (links and the NE before each link, toward the site)
    auto path = [&](int s, std::vector<std::pair<int, int>>& out) {
        out.clear();
        const int core = T.ne[s].core;
        const int c = core >= 0 ? tf.coreIdx[core] : -1;
        if (c < 0)
        {
            return;
        }
        for (int x = s, g = 0; x != core && g < static_cast<int>(N); ++g)
        {
            const int l = tf.pl[c][x], p = tf.pn[c][x];
            if (l < 0 || p < 0)
            {
                out.clear();
                return;
            }
            out.emplace_back(l, p); // link l, parent p (direction p -> x is downstream)
            x = p;
        }
    };
    std::vector<std::pair<int, int>> pth;
    if (tf.on610)
    {
        // 6.10: the site's level is sized on its routed first hop and the number of sites routed over it
        std::vector<int> cnt(L, 0), first(N, -1);
        for (size_t s = 0; s < N; ++s)
        {
            if (T.ne[s].isCore)
            {
                continue;
            }
            path(static_cast<int>(s), pth);
            if (!pth.empty())
            {
                first[s] = pth.front().first;
                for (auto& h : pth)
                {
                    ++cnt[h.first];
                }
            }
        }
        for (size_t s = 0; s < N; ++s)
        {
            const Ne& n = T.ne[s];
            if (n.isCore || first[s] < 0 || tot[s] <= 0)
            {
                continue;
            }
            double capAcc = n.treeLink >= 0 ? T.lk[n.treeLink].capMbps : 0;
            if (capAcc <= 0)
            {
                for (int l : n.links)
                {
                    capAcc = std::max(capAcc, T.lk[l].capMbps);
                }
            }
            const double capR = T.lk[first[s]].capMbps;
            if (capAcc > 0 && capR > 0)
            {
                const double util = tot[s] * std::max(1, n.subtreeSize) / capAcc;
                tot[s] = util * capR / std::max(1, cnt[first[s]]);
            }
        }
    }
    tf.idle.assign(N, 0);
    tf.idleSites = 0;
    if (tf.on74)
    {
        // per topology: ports that already read 0 at the peak hour (radio link-directions whose routed or tree
        // load x max daily envelope < 0.5 Mbit/s at the base level) count toward the population's zero-port share,
        // so the idle class shrinks where the topology is already idle (generator_orig: none)  [INF]
        std::vector<double> ld0(L * 2, 0.0);
        for (size_t i = 0; i < N; ++i)
        {
            if (T.ne[i].isCore || tot[i] <= 0)
            {
                continue;
            }
            const double t0 = tot[i] * demandScale, dn = t0 / (1.0 + C.upDownRatio), up = t0 - dn;
            if (tf.on610)
            {
                path(static_cast<int>(i), pth);
                for (auto& h : pth)
                {
                    const int l = h.first, dDown = T.lk[l].a == h.second ? 0 : 1;
                    ld0[l * 2 + dDown] += dn;
                    ld0[l * 2 + (1 - dDown)] += up;
                }
            }
            else
            {
                for (int x = static_cast<int>(i); x >= 0 && T.ne[x].father >= 0; x = T.ne[x].father)
                {
                    const int l = T.ne[x].treeLink;
                    if (l < 0)
                    {
                        continue;
                    }
                    const int dDown = T.lk[l].a == T.ne[x].father ? 0 : 1;
                    ld0[l * 2 + dDown] += dn;
                    ld0[l * 2 + (1 - dDown)] += up;
                }
            }
        }
        double envMax = 0;
        for (double e : C.diurnalEth)
        {
            envMax = std::max(envMax, e);
        }
        envMax *= std::max(1.0, C.weekendFactor);
        int nP = 0, nZ = 0;
        for (size_t l = 0; l < L; ++l)
        {
            if (!T.lk[l].isRadio)
            {
                continue;
            }
            for (int d = 0; d < 2; ++d)
            {
                ++nP;
                nZ += ld0[l * 2 + d] * envMax < 0.5 ? 1 : 0;
            }
        }
        tf.baseZero = nP > 0 ? static_cast<double>(nZ) / nP : 0.0;
        tf.idleEff = tf.idleTarget > 0 ? tf.idleShare * std::max(0.0, 1.0 - tf.baseZero / tf.idleTarget) : 0.0;
        // [INT fix of TF 7.4] the idle class is drawn before the faults are parsed: never make a
        // scenario's target, its DCN subtree (the traffic through the target) or its core path idle.  The fault list
        // is pre-parsed here (ParseFaults is a pure function of the same arguments as in Init); the draws below are
        // unchanged, an exempt site only skips the idle branch.
        std::vector<char> keep(N, 0);
        {
            const std::vector<Fault> pre = ParseFaults(cfg.faults, T, simS, cfg.seed);
            std::vector<char> tgt(N, 0), path(N, 0);
            auto ok = [&](int n) { return n >= 0 && n < static_cast<int>(N); };
            auto mark = [&](int n) {
                if (ok(n))
                {
                    tgt[n] = 1;
                }
            };
            // [INT] a hop a-b on the DCN tree: the traffic through it comes from the far end's subtree, so the far end
            // is the target and the near end keeps only its core path (as a target the near end would exempt its whole
            // subtree, i.e. every site when it is the core); any other pair: both ends are targets
            auto hop = [&](int a, int b) {
                if (ok(a) && ok(b) && T.ne[b].father == a)
                {
                    tgt[b] = 1;
                    path[a] = 1;
                }
                else if (ok(a) && ok(b) && T.ne[a].father == b)
                {
                    tgt[a] = 1;
                    path[b] = 1;
                }
                else
                {
                    mark(a);
                    mark(b);
                }
            };
            for (const auto& f : pre)
            {
                const bool lkEnd = f.link >= 0 && f.link < static_cast<int>(T.lk.size()) &&
                                   (f.ne == T.lk[f.link].a || f.ne == T.lk[f.link].b);
                if (!lkEnd)
                {
                    mark(f.ne); // an end of the fault's own link is covered by hop() below
                }
                hop(f.fromNe, f.toNe);
                for (int n : f.groupNes)
                {
                    mark(n);
                }
                for (int l : {f.link, f.backupLink})
                {
                    if (l >= 0 && l < static_cast<int>(T.lk.size()))
                    {
                        hop(T.lk[l].a, T.lk[l].b);
                    }
                }
            }
            for (size_t x = 0; x < N; ++x)
            {
                bool below = false; // x is a target or lies in a target's subtree
                for (int y = static_cast<int>(x), g = 0; y >= 0 && g <= static_cast<int>(N); y = T.ne[y].father, ++g)
                {
                    below = below || tgt[y];
                }
                if (below)
                {
                    keep[x] = 1;
                }
                if (tgt[x] || path[x]) // the core path of a target (and the near end of a target hop)
                {
                    keep[x] = 1;
                    for (int y = T.ne[x].father, g = 0; y >= 0 && g <= static_cast<int>(N); y = T.ne[y].father, ++g)
                    {
                        keep[y] = 1;
                    }
                }
            }
        }
        for (size_t s = 0; s < N; ++s)
        {
            if (T.ne[s].isCore)
            {
                continue;
            }
            Rng r(HashSeed(cfg.seed, RK_TF_LEVEL, static_cast<uint64_t>(T.ne[s].id)));
            const double u = r.U(), z = r.Normal(), v = r.U();
            if (u < tf.idleEff && !keep[s])
            {
                tf.idle[s] = 1;
                ++tf.idleSites;
                idleLv[s] = tf.idleLo * std::pow(tf.idleHi / tf.idleLo, v); // [INF] log-uniform lo..hi
                tot[s] = 0;
            }
            else
            {
                tot[s] *= std::exp(tf.levelSd * z - 0.5 * tf.levelSd * tf.levelSd);
            }
        }
    }
    // network-wide level: mean utilisation over link-directions = mean of eth.util_avg_pct (as InitDemand),
    // with the load on the routed paths (6.10) or the DCN tree; idle sites carry ~0 and are not rescaled
    std::vector<double> load(L * 2, 0.0);
    for (size_t i = 0; i < N; ++i)
    {
        if (T.ne[i].isCore || tot[i] <= 0)
        {
            continue;
        }
        const double dn = tot[i] / (1.0 + C.upDownRatio), up = tot[i] - dn;
        if (tf.on610)
        {
            path(static_cast<int>(i), pth);
            for (auto& h : pth)
            {
                const int l = h.first, dDown = T.lk[l].a == h.second ? 0 : 1;
                load[l * 2 + dDown] += dn;
                load[l * 2 + (1 - dDown)] += up;
            }
        }
        else
        {
            for (int x = static_cast<int>(i); x >= 0 && T.ne[x].father >= 0; x = T.ne[x].father)
            {
                const int l = T.ne[x].treeLink;
                if (l < 0)
                {
                    continue;
                }
                const int dDown = T.lk[l].a == T.ne[x].father ? 0 : 1;
                load[l * 2 + dDown] += dn;
                load[l * 2 + (1 - dDown)] += up;
            }
        }
    }
    double su = 0;
    int nu = 0;
    for (size_t l = 0; l < L; ++l)
    {
        if (T.lk[l].capMbps <= 0)
        {
            continue;
        }
        for (int d = 0; d < 2; ++d)
        {
            su += 100.0 * load[l * 2 + d] / T.lk[l].capMbps;
            ++nu;
        }
    }
    const double target = C.utilAvgPct.Mean();
    demandScale = (su > 0 && nu > 0) ? target / (su / nu) : 1.0;
    std::vector<double> lv(N, 0.0);
    for (size_t i = 0; i < N; ++i)
    {
        lv[i] = T.ne[i].isCore ? 0.0 : (tf.idle[i] ? idleLv[i] : tot[i] * demandScale);
    }
    if (tf.on74 && tf.capUtil > 0)
    {
        // 7.4 capacity planning [INF]: real links are dimensioned for their traffic (Network A OTU never > 0), so
        // the level spread must not run a link full: a link-direction whose mean load x the daily peak x the
        // in-hour peak factor exceeds eth.level_cap_util of its capacity scales down the busy sites routed over
        // it (iterated; no network rescale afterwards, so the mean utilisation can end slightly below target)
        double envMax = 0;
        for (double e : C.diurnalEth)
        {
            envMax = std::max(envMax, e);
        }
        envMax *= std::max(1.0, C.weekendFactor) * tf.capPeak;
        // link-directions a site loads: (ld, down share) along its routed path (6.10) or its DCN tree path
        auto hops = [&](int i, std::vector<std::pair<int, bool>>& out) {
            out.clear();
            if (tf.on610)
            {
                path(i, pth);
                for (auto& h : pth)
                {
                    const int l = h.first, dDown = T.lk[l].a == h.second ? 0 : 1;
                    out.emplace_back(l * 2 + dDown, true);
                    out.emplace_back(l * 2 + (1 - dDown), false);
                }
            }
            else
            {
                for (int x = i; x >= 0 && T.ne[x].father >= 0; x = T.ne[x].father)
                {
                    const int l = T.ne[x].treeLink;
                    if (l >= 0)
                    {
                        const int dDown = T.lk[l].a == T.ne[x].father ? 0 : 1;
                        out.emplace_back(l * 2 + dDown, true);
                        out.emplace_back(l * 2 + (1 - dDown), false);
                    }
                }
            }
        };
        std::vector<std::pair<int, bool>> hp;
        std::vector<char> capped(N, 0);
        for (int it = 0; it < 6; ++it)
        {
            std::vector<double> ldv(L * 2, 0.0), fac(L * 2, 1.0);
            for (size_t i = 0; i < N; ++i)
            {
                if (T.ne[i].isCore || tf.idle[i] || lv[i] <= 0)
                {
                    continue;
                }
                const double dn = lv[i] / (1.0 + C.upDownRatio), up = lv[i] - dn;
                hops(static_cast<int>(i), hp);
                for (auto& h : hp)
                {
                    ldv[h.first] += h.second ? dn : up;
                }
            }
            bool any = false;
            for (size_t ld = 0; ld < L * 2; ++ld)
            {
                const double cap = T.lk[ld / 2].capMbps, pk = ldv[ld] * envMax;
                if (cap > 0 && pk > tf.capUtil * cap)
                {
                    fac[ld] = tf.capUtil * cap / pk;
                    any = true;
                }
            }
            if (!any)
            {
                break;
            }
            for (size_t i = 0; i < N; ++i)
            {
                if (T.ne[i].isCore || tf.idle[i] || lv[i] <= 0)
                {
                    continue;
                }
                hops(static_cast<int>(i), hp);
                double m = 1.0;
                for (auto& h : hp)
                {
                    m = std::min(m, fac[h.first]);
                }
                if (m < 1.0)
                {
                    lv[i] *= m;
                    capped[i] = 1;
                }
            }
        }
        for (size_t i = 0; i < N; ++i)
        {
            tf.cappedSites += capped[i] ? 1 : 0;
        }
    }
    for (size_t i = 0; i < N; ++i)
    {
        if (T.ne[i].isCore)
        {
            continue;
        }
        ns[i].baseDown = lv[i] / (1.0 + C.upDownRatio);
        ns[i].baseUp = lv[i] - ns[i].baseDown;
    }
}

// 9.1 / 9.2 at low fidelity, end of StepTrafficLow: payload per link-direction split TCP / UDP, with the TCP
// response (9.2) on the TCP flows.  Reads the flows; changes nothing the original-code layer reads.
void Engine::TfLowCounters()
{
    if (!tf.on91 && !tf.on92)
    {
        return;
    }
    std::fill(tf.payT.begin(), tf.payT.end(), 0.0);
    std::fill(tf.payU.begin(), tf.payU.end(), 0.0);
    if (tf.tcpC.size() != flows.size())
    {
        tf.tcpC.resize(flows.size());
        tf.dC.assign(flows.size(), 0.0);
        for (size_t i = 0; i < flows.size(); ++i)
        {
            tf.tcpC[i] = TfTcp(static_cast<uint64_t>(flows[i].site), flows[i].down ? 0 : 1) ? 1 : 0;
        }
    }
    if (tf.tcpV.size() != vflows.size())
    {
        tf.tcpV.resize(vflows.size());
        tf.dV.assign(vflows.size(), 0.0);
        for (size_t j = 0; j < vflows.size(); ++j)
        {
            tf.tcpV[j] = TfTcp(1000000 + j / 2, j % 2) ? 1 : 0;
        }
    }
    auto add = [&](const FlowRec& f, bool tcp, double& D) {
        double resp = 1.0;
        if (tcp && tf.on92)
        {
            // a second with loss on the path (errored hop, lossy node, cut) removes beta of the remaining
            // throughput (D += beta (1 - D)); D recovers with time constant tau (both fitted on the real
            // throughput dip in errored bins).  Reported counters only: the flow's allocation is unchanged.
            // [INT fix of TF 9.2] bounded under persistent partial loss: a loss second moves D
            // towards a ceiling Dcap = min(1, sqrt(p / p_ref)) of the path loss p = 1 - survEnd (Mathis-like
            // sqrt(p) dependence [ASM]; p >= p_ref = full collapse as before, e.g. cuts, LOF and SES-level errors);
            // a flow without demand (survEnd 0 by construction) is not a loss
            const double p = 1.0 - f.survEnd;
            if (f.demand > 0 && p > 1e-12)
            {
                const double cap = std::min(1.0, std::sqrt(p / tf.lossRef));
                D = D < cap ? cap - (cap - D) * (1.0 - tf.beta) : std::max(cap, D * tf.decay);
            }
            else
            {
                D *= tf.decay;
            }
            resp = 1.0 - D;
        }
        std::vector<double>& P = tcp ? tf.payT : tf.payU;
        for (size_t i = 0; i < f.hops.size(); ++i)
        {
            P[f.hops[i]] += f.alloc * f.survB[i] * resp;
        }
    };
    for (size_t i = 0; i < flows.size(); ++i)
    {
        add(flows[i], tf.tcpC[i] != 0, tf.dC[i]);
    }
    for (size_t j = 0; j < vflows.size(); ++j)
    {
        add(vflows[j], tf.tcpV[j] != 0, tf.dV[j]);
    }
}

// throughput of link-direction (l, d) this second as the Ethernet counter reads it (AccumulateEth)
double Engine::TfRaw(int l, int d, double old) const
{
    if (high ? !tf.on91 : !(tf.on91 || tf.on92))
    {
        return old;
    }
    const size_t ld = static_cast<size_t>(l) * 2 + static_cast<size_t>(d);
    if (!tf.on91)
    {
        return tf.payT[ld] + tf.payU[ld]; // 9.2 only (low): payload with the TCP response
    }
    return tf.payT[ld] * tf.fT + tf.payU[ld] * tf.fU + tf.payT[ld ^ 1] * tf.fAck;
}

// 7.6: classes drawn once, at the first bin written (the faults and their footprints are known by then)
void Engine::TfArtefacts()
{
    tf.artDone = true;
    const size_t L = T.lk.size(), N = T.ne.size();
    tf.frozen.assign(2 * L, 0);
    tf.frozenRow.assign(2 * L, std::vector<double>());
    tf.standFrom.assign(cd.size(), -1);
    tf.standTo.assign(cd.size(), -1);
    if (!tf.on76 || (tf.frozenShare <= 0 && tf.standShare <= 0))
    {
        return;
    }
    // never on a scenario's signature: links of every fault footprint, of its NEs and of their core paths
    tf.exLink.assign(L, 0);
    std::vector<std::pair<int, int>> pth;
    auto exNe = [&](int n) {
        if (n < 0 || n >= static_cast<int>(N))
        {
            return;
        }
        for (int l : T.ne[n].links)
        {
            tf.exLink[l] = 1;
        }
        const int core = T.ne[n].core;
        const int c = (T.ne[n].isCore || core < 0) ? -1 : tf.coreIdx[core];
        for (int x = n, g = 0; c >= 0 && x != core && g < static_cast<int>(N); ++g)
        {
            const int l = tf.pl[c][x];
            if (l < 0)
            {
                break;
            }
            tf.exLink[l] = 1;
            x = tf.pn[c][x];
        }
    };
    for (const auto& f : faults)
    {
        if (f.link >= 0)
        {
            tf.exLink[f.link] = 1;
        }
        if (f.backupLink >= 0)
        {
            tf.exLink[f.backupLink] = 1;
        }
        for (int l : f.affLink)
        {
            tf.exLink[l] = 1;
        }
        for (int l : f.rootLink)
        {
            tf.exLink[l] = 1;
        }
        for (int n : {f.ne, f.fromNe, f.toNe})
        {
            exNe(n);
        }
        for (int n : f.affNe)
        {
            exNe(n);
        }
        for (int n : f.rootNe)
        {
            exNe(n);
        }
        for (int n : f.pathNes)
        {
            exNe(n);
        }
        for (int n : f.groupNes)
        {
            exNe(n);
        }
    }
    for (size_t l = 0; l < L; ++l)
    {
        tf.nExcluded += tf.exLink[l] ? 1 : 0;
    }
    const int64_t nb = std::max(1, nBins);
    for (size_t l = 0; l < L; ++l)
    {
        if (tf.exLink[l])
        {
            continue;
        }
        const Lk& Lk_ = T.lk[l];
        const uint64_t key = static_cast<uint64_t>(T.ne[Lk_.a].id) * 1000003ULL + static_cast<uint64_t>(T.ne[Lk_.b].id);
        for (int side = 0; side < 2; ++side)
        {
            if (tf.frozenShare > 0 && TfU(HashSeed(cfg.seed, RK_TF_ART, key, static_cast<uint64_t>(side))) < tf.frozenShare)
            {
                tf.frozen[l * 2 + side] = 1;
                ++tf.nFrozen;
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"artefact_frozen_eth_counters\",\"target\":\"" << Lk_.id << "\",\"t0\":0,\"t1\":"
                   << simS << ",\"params\":{\"side\":\"" << (side == 0 ? 'A' : 'Z') << "\",\"step\":\"7.6\"},\"affected_ne_ids\":["
                   << T.ne[side == 0 ? Lk_.a : Lk_.b].id << "],\"affected_link_ids\":[\"" << Lk_.id
                   << "\"],\"root_ne_ids\":[],\"root_link_ids\":[]}";
                truthBg.push_back(os.str());
            }
            if (!Lk_.isRadio || tf.standShare <= 0)
            {
                continue;
            }
            for (int k = 0; k < Lk_.nCar; ++k)
            {
                const uint64_t h = HashSeed(cfg.seed, RK_TF_ART, key, 1000 + static_cast<uint64_t>(k) * 2 + static_cast<uint64_t>(side));
                if (TfU(h) >= tf.standShare)
                {
                    continue;
                }
                // one contiguous stretch of standBinShare of the run, random start (wraps around)
                const int64_t len = std::max<int64_t>(1, static_cast<int64_t>(std::llround(tf.standBinShare * static_cast<double>(nb))));
                const int64_t from = static_cast<int64_t>(TfU(HashSeed(cfg.seed, RK_TF_ART, key, 2000 + static_cast<uint64_t>(k) * 2 + static_cast<uint64_t>(side))) * static_cast<double>(nb));
                const int c = CdIndex(static_cast<int>(l), k, side == 0 ? 1 : 0); // received at this side
                tf.standFrom[c] = static_cast<int>(from);
                tf.standTo[c] = static_cast<int>(from + len);
                ++tf.nStanding;
                const int64_t a0 = from * 900, a1 = std::min<int64_t>(simS, (from + len) * 900);
                std::ostringstream os;
                os << "{\"id\":\"BG\",\"kind\":\"artefact_standing_outage\",\"target\":\"" << Lk_.id << "\",\"t0\":" << a0
                   << ",\"t1\":" << a1 << ",\"params\":{\"side\":\"" << (side == 0 ? 'A' : 'Z') << "\",\"carrier\":" << (k + 1)
                   << ",\"wraps\":" << (from + len > nb ? "true" : "false") << ",\"pm_only\":true,\"step\":\"7.6\"},\"affected_ne_ids\":["
                   << T.ne[side == 0 ? Lk_.a : Lk_.b].id << "],\"affected_link_ids\":[\"" << Lk_.id
                   << "\"],\"root_ne_ids\":[],\"root_link_ids\":[]}";
                truthBg.push_back(os.str());
            }
        }
    }
}

// 7.6: the radio row of a standing carrier-end reads UAS = 900 (ES, SES, BBE 0) inside its stretch; RSL as is
const RadioAcc& Engine::TfRadio(const RadioAcc& R, int l, int k, int side, int bin)
{
    if (!tf.on76)
    {
        return R;
    }
    if (!tf.artDone)
    {
        TfArtefacts();
    }
    if (tf.standFrom.empty())
    {
        return R;
    }
    const int c = CdIndex(l, k, side == 0 ? 1 : 0);
    const int nb = std::max(1, nBins);
    const int f = tf.standFrom[c], t = tf.standTo[c];
    if (f < 0 || !((bin >= f && bin < t) || (t > nb && bin < t - nb)))
    {
        return R;
    }
    tf.tmp = R;
    tf.tmp.uas = 900;
    tf.tmp.es = 0;
    tf.tmp.ses = 0;
    tf.tmp.bbe = 0;
    return tf.tmp;
}

// 7.5 (low fidelity) and 7.6 (both): the Ethernet row of link l, side, bin
void Engine::TfEthRow(int l, int side, int bin, const EthAcc& E, double& cPk, double& cAvg, double& tPk, double& tAvg,
                      double& uPk, double& uAvg, int& uEx, int& tEx, int& cEx)
{
    if (!high && tf.on75)
    {
        const Lk& Lk_ = T.lk[l];
        const uint64_t key = static_cast<uint64_t>(T.ne[Lk_.a].id) * 1000003ULL + static_cast<uint64_t>(T.ne[Lk_.b].id);
        Rng rp(HashSeed(cfg.seed, RK_TF_PEAK, key, static_cast<uint64_t>(side), 0));
        Rng rb(HashSeed(cfg.seed, RK_TF_PEAK, key, static_cast<uint64_t>(side), static_cast<uint64_t>(bin) + 1));
        const double zp = rp.Normal(), zb = rb.Normal(), ub = rb.U();
        const double z = tf.prRho * zp + std::sqrt(1.0 - tf.prRho * tf.prRho) * zb;
        const double u = 0.5 * std::erfc(-z / std::sqrt(2.0));
        const double at = tAvg;
        // [INF] below 1 Mbit/s a bin holds a burst with p = AT (as in Network A)
        double pk = at >= 1.0 ? at * TfRatioAt(tf, at, u) : (ub < at ? TfRatioAt(tf, 1.0, u) : at);
        pk = std::max(at, pk);
        if (cPk > 0)
        {
            pk = std::min(pk, cPk);
        }
        const bool sat = E.utilPeak >= 99.9; // the fluid hit the capacity: keep the saturation peak (R-3, R-4)
        if (sat)
        {
            pk = std::max(pk, E.tputPeak);
        }
        tPk = pk;
        const double cref = cAvg > 0 ? cAvg : cPk;
        double up = cref > 0 ? std::min(100.0, 100.0 * pk / cref) : 0.0;
        if (sat)
        {
            up = std::max(up, E.utilPeak);
        }
        uPk = std::max(uAvg, up);
    }
    if (tf.on76)
    {
        if (!tf.artDone)
        {
            TfArtefacts();
        }
        const size_t ld = static_cast<size_t>(l) * 2 + static_cast<size_t>(side);
        if (!tf.frozen.empty() && tf.frozen[ld])
        {
            std::vector<double>& r = tf.frozenRow[ld];
            if (r.empty())
            {
                r = {cPk, cAvg, tPk, tAvg, uPk, uAvg, static_cast<double>(uEx), static_cast<double>(tEx), static_cast<double>(cEx)};
            }
            cPk = r[0];
            cAvg = r[1];
            tPk = r[2];
            tAvg = r[3];
            uPk = r[4];
            uAvg = r[5];
            uEx = static_cast<int>(r[6]);
            tEx = static_cast<int>(r[7]);
            cEx = static_cast<int>(r[8]);
        }
    }
}

// 9.2 (high): no default FqCoDel root queue (Ipv4AddressHelper::Assign installs one), device queue = qMs of
// the planned capacity at the real rate (in packets; the scaled device drains it rateScale times slower)
void Engine::TfHighQueues(ns3::NetDeviceContainer& d, int l)
{
    if (!tf.on92)
    {
        return;
    }
    ns3::TrafficControlHelper tch;
    tch.Uninstall(d);
    const double bits = (static_cast<double>(std::max<uint32_t>(64, cfg.pktSize)) + 32 + 20 + 2) * 8.0;
    const double cap = std::max(0.0, T.lk[l].capMbps) * 1e6;
    const int n = std::max(tf.qMin, std::min(tf.qMax, static_cast<int>(std::ceil(tf.qMs / 1000.0 * cap / bits))));
    for (uint32_t i = 0; i < d.GetN(); ++i)
    {
        ns3::Ptr<ns3::PointToPointNetDevice> p = ns3::DynamicCast<ns3::PointToPointNetDevice>(d.Get(i));
        if (p && p->GetQueue())
        {
            p->GetQueue()->SetMaxSize(ns3::QueueSize(ns3::QueueSizeUnit::PACKETS, static_cast<uint32_t>(n)));
        }
    }
    ++tf.qSet;
}

// 9.1 (high): count the payload of every packet a device sends (TCP / UDP split)
void Engine::TfHighDevice(ns3::Ptr<ns3::PointToPointNetDevice> dev, int s, int l)
{
    if (!tf.on91)
    {
        return;
    }
    dev->TraceConnectWithoutContext("PhyTxEnd", ns3::MakeBoundCallback(&TfCountPay, &tf.hiPay[s][static_cast<size_t>(l)]));
}

// 9.2 (high): RTO for scaled time.  At rateScale r one segment takes r times its real serialisation time per
// hop, so a path's round trip is seconds; MinRto (ns-3 default 1 s) and the first RTT estimate are set to twice
// the p90 over sites of the round-trip serialisation of one segment on the site's static path [INF]
void Engine::TfHighTcp(double rs, uint32_t pkt)
{
    if (!tf.on92)
    {
        return;
    }
    const double bits = (static_cast<double>(pkt) + 32 + 20 + 2) * 8.0;
    std::vector<double> rt;
    const size_t N = T.ne.size();
    for (size_t s = 0; s < N; ++s)
    {
        const int core = T.ne[s].core;
        const int c = (T.ne[s].isCore || core < 0) ? -1 : tf.coreIdx[core];
        if (c < 0)
        {
            continue;
        }
        double x = 0;
        bool ok = true;
        for (int y = static_cast<int>(s), g = 0; y != core && g < static_cast<int>(N); ++g)
        {
            const int l = tf.pl[c][y];
            if (l < 0)
            {
                ok = false;
                break;
            }
            x += bits / std::max(1000.0, T.lk[l].capMbps * 1e6 / rs);
            y = tf.pn[c][y];
        }
        if (ok)
        {
            rt.push_back(2.0 * x);
        }
    }
    double p90 = 0;
    if (!rt.empty())
    {
        std::sort(rt.begin(), rt.end());
        p90 = rt[std::min(rt.size() - 1, static_cast<size_t>(0.9 * static_cast<double>(rt.size())))];
    }
    tf.minRto = std::max(1.0, 2.0 * p90);
    ns3::Config::SetDefault("ns3::TcpSocketBase::MinRto", ns3::TimeValue(ns3::Seconds(tf.minRto)));
    ns3::Config::SetDefault("ns3::RttEstimator::InitialEstimation", ns3::TimeValue(ns3::Seconds(tf.minRto)));
}

// 9.1 (high): payload of the second that just ended -> Mbit/s per link-direction (real units)
void Engine::TfHighCollect(double rs)
{
    if (!tf.on91)
    {
        return;
    }
    for (size_t l = 0; l < T.lk.size(); ++l)
    {
        for (int d = 0; d < 2; ++d)
        {
            TfPay& p = tf.hiPay[d][l];
            tf.payT[l * 2 + d] = static_cast<double>(p.tcp) * 8.0 / 1e6 * rs;
            tf.payU[l * 2 + d] = static_cast<double>(p.udp) * 8.0 / 1e6 * rs;
            p = TfPay();
        }
    }
}

// manifest traffic block: fidelity-independent "tf" object; high-only values under traffic.tcp_* (fidelity gate)
std::string Engine::TfManifest() const
{
    if (cfg.legacy)
    {
        return "";
    }
    std::ostringstream f;
    f << ",\"tf\":{\"steps_on\":[";
    bool first = true;
    const std::pair<const char*, bool> st[] = {{"6.10", tf.on610}, {"7.4", tf.on74}, {"7.5", tf.on75},
                                               {"7.6", tf.on76},   {"9.1", tf.on91}, {"9.2", tf.on92}};
    for (const auto& s : st)
    {
        if (s.second)
        {
            f << (first ? "" : ",") << "\"" << s.first << "\"";
            first = false;
        }
    }
    f << "],\"idle_sites\":" << tf.idleSites << ",\"idle_site_share\":" << Fmt(tf.idleShare, 4)
      << ",\"idle_port_target\":" << Fmt(tf.idleTarget, 4) << ",\"base_zero_port_share\":" << Fmt(tf.baseZero, 4)
      << ",\"idle_share_effective\":" << Fmt(tf.idleEff, 4) << ",\"capped_sites\":" << tf.cappedSites
      << ",\"level_logsd\":" << Fmt(tf.levelSd, 4) << ",\"byte_factor_tcp\":" << Fmt(tf.fT, 5)
      << ",\"byte_factor_udp\":" << Fmt(tf.fU, 5) << ",\"ack_factor\":" << Fmt(tf.fAck, 5)
      << ",\"tcp_recovery_tau_s\":" << Fmt(tf.tau, 2) << ",\"frozen_eth_ports\":" << tf.nFrozen
      << ",\"standing_carrier_ends\":" << tf.nStanding << ",\"artefact_excluded_links\":" << tf.nExcluded << "}";
    if (high)
    {
        f << ",\"tcp_tf_min_rto_s\":" << Fmt(tf.minRto, 3) << ",\"tcp_tf_queue_ms\":" << Fmt(tf.on92 ? tf.qMs : 0.0, 2)
          << ",\"tcp_tf_queues_set\":" << tf.qSet;
    }
    return f.str();
}
// [TF] end of block

void Engine::WriteStatic()
{
    std::ofstream fn(cfg.outDir + "/nodes.csv");
    fn << "id,name,ip,lat,lon,role,father_id,mgmt_group,power_group,device_type\n";
    for (const auto& n : T.ne)
    {
        fn << n.id << ',' << CsvEsc(n.name) << ',' << n.ip << ',' << (n.hasLatLon ? Fmt(n.lat, 6) : "") << ','
           << (n.hasLatLon ? Fmt(n.lon, 6) : "") << ',' << n.role << ','
           << (n.father >= 0 ? std::to_string(T.ne[n.father].id) : "") << ',' << CsvEsc(n.mgmtGroup) << ','
           << CsvEsc(n.powerGroup) << ',' << CsvEsc(n.deviceType) << '\n';
    }
    std::ofstream fl(cfg.outDir + "/links.csv");
    fl << "link_id,a,b,type,distance_km,freq_mhz,bandwidth_mhz,n_carriers,xpic,designed_rsl_dbm,tx_power_dbm,"
          "rx_threshold_dbm,capacity_mbps,protection,planned_min_profile,planned_max_profile,planned_tput_mbps";
    // realism v1 (0.7d): configured ACM mode and ATPC per link, appended at the end,
    // so the writer stops inferring the mode from the run's PM.  The simulator adapts every radio carrier
    // (Adaptive); ATPC is the per-link draw L.atpc (model.atpc_share, 0 by default).  Wired: no ACM mode.
    // step 0.1: drawn 1727 threshold of each receiving end (highest over its carriers), after the config columns
    // Phase 1 (4.3): device type of each link end (per-end real types, Network E proxies, or the joint draw)
    fl << (cfg.legacy ? "\n" : ",acm_mode,atpc,rsl_oor_dbm_a,rsl_oor_dbm_z,device_type_a,device_type_z\n");
    for (const auto& L : T.lk)
    {
        fl << L.id << ',' << T.ne[L.a].id << ',' << T.ne[L.b].id << ',' << L.type << ',' << Fmt(L.distKm, 3) << ','
           << Fmt(L.freqMhz, 0) << ',' << Fmt(L.bwMhz, 1) << ',' << L.nCar << ',' << (L.xpic ? "true" : "false") << ','
           << Fmt(L.designedRsl, 1) << ',' << Fmt(L.txPower, 1) << ',' << Fmt(L.rxThr, 1) << ','
           << Fmt(L.capMbps, 3) << ',' << L.protection << ',' << (L.isRadio ? "0" : "") << ','
           << (L.isRadio ? std::to_string(L.maxProfile) : "") << ',' << Fmt(L.capMbps, 3);
        if (!cfg.legacy)
        {
            fl << ',' << (L.isRadio ? (L.acmMode.empty() ? std::string("Adaptive") : L.acmMode) : std::string()) << ','
               << (L.isRadio && L.atpc ? 1 : 0); // [TC] 3.1 configured mode
            const int li = static_cast<int>(&L - &T.lk[0]);
            for (int side = 0; side < 2; ++side)
            {
                double v = OorEnd(li, side);
                fl << ',' << (std::isnan(v) ? "" : Fmt(v, 1));
            }
            fl << ',' << CsvEsc(L.isRadio ? (L.dtA.empty() ? T.ne[L.a].deviceType : L.dtA) : "") << ','
               << CsvEsc(L.isRadio ? (L.dtB.empty() ? T.ne[L.b].deviceType : L.dtB) : "");
        }
        fl << '\n';
    }
    fRadio.open(cfg.outDir + "/pm_radio.csv");
    fRadio << "link_id,carrier,side,t_end,rsl_min,rsl_max,tsl_min,tsl_max,mse_min,mse_max,xpi_min,xpi_max,"
              "acm_min_profile,acm_max_profile,bitrate_min_mbps,bitrate_max_mbps,es,ses,uas,bbe,"
              "rsl_exceed_s,tsl_exceed_s,mse_exceed_s,xpi_exceed_s,rsl2_exceed_s"
           << (cfg.legacy ? "\n" : ",incomplete\n"); // Phase 1 7.2 (both fidelities)
    fEth.open(cfg.outDir + "/pm_eth.csv");
    fEth << "link_id,side,t_end,cap_peak_mbps,cap_avg_mbps,tput_peak_mbps,tput_avg_mbps,util_peak_pct,util_avg_pct,"
            "util_exceed_s,tput_exceed_s,cap_exceed_s"
         << (cfg.legacy ? "\n" : ",incomplete\n"); // Phase 1 7.2 (both fidelities)
    if (cfg.emit1s)
    {
        MkDir(cfg.outDir + "/debug_1s");
        fDbgRf.open(cfg.outDir + "/debug_1s/rf_1s.csv");
        fDbgRf << "t,link_id,carrier,side,rsl,rsl_true,mse,profile,bitrate_mbps,lof,es,ses,unavailable\n";
        fDbgEth.open(cfg.outDir + "/debug_1s/eth_1s.csv");
        fDbgEth << "t,link_id,side,cap_mbps,tput_mbps\n";
        fDbgNe.open(cfg.outDir + "/debug_1s/ne_1s.csv");
        fDbgNe << "t,ne_id,powered,mgmt_forwarding,reachable\n";
    }
    if (cfg.emitOrigState)
    {
        OrigOpen();
    }
}

static std::string IdList(const Topo& T, const std::set<int>& s, bool links)
{
    std::vector<std::string> v;
    for (int x : s)
    {
        v.push_back(links ? "\"" + T.lk[x].id + "\"" : std::to_string(T.ne[x].id));
    }
    if (!links)
    {
        std::sort(v.begin(), v.end(), [](const std::string& a, const std::string& b) { return std::stoll(a) < std::stoll(b); });
    }
    std::string o;
    for (size_t i = 0; i < v.size(); ++i)
    {
        o += (i ? "," : "") + v[i];
    }
    return o;
}

void Engine::WriteTruth()
{
    std::ofstream f(cfg.outDir + "/truth.json");
    f << "[\n";
    bool first = true;
    for (const auto& F : faults)
    {
        f << (first ? "" : ",\n") << "{\"id\":\"" << F.id << "\",\"spec\":\"" << JsonEsc(F.spec) << "\",\"target\":\""
          << JsonEsc(F.targetStr) << "\",\"params\":{";
        bool fp = true;
        for (auto& kv : F.p)
        {
            f << (fp ? "" : ",") << "\"" << kv.first << "\":";
            if (IsNumber(kv.second))
            {
                f << kv.second;
            }
            else
            {
                f << "\"" << JsonEsc(kv.second) << "\"";
            }
            fp = false;
        }
        int64_t t1 = (F.id == "P-16" && F.S("drift") == "ramp") ? simS : std::min(simS, F.t1);
        f << "},\"t0\":" << F.t0 << ",\"t1\":" << t1 << ",\"t0_epoch\":" << Epoch(F.t0) << ",\"t1_epoch\":" << Epoch(t1)
          << ",\"affected_ne_ids\":[" << IdList(T, F.affNe, false) << "],\"affected_link_ids\":["
          << IdList(T, F.affLink, true) << "],\"root_ne_ids\":[" << IdList(T, F.rootNe, false)
          << "],\"root_link_ids\":[" << IdList(T, F.rootLink, true) << "]";
        if (!cfg.legacy && F.id == "P-14" && !F.cells.empty())
        {
            // step 0.1: peak rain-cell attenuation of every affected link over the fault
            // window (60-s samples of the track, as the footprint), so the regression gate can tell whether a
            // link end's 1727 threshold was crossed.  Truth metadata only.
            f << ",\"peak_att_db\":{";
            bool fa = true;
            for (int l : F.affLink)
            {
                double mx = 0;
                for (int64_t t = F.t0; t < std::min(simS, F.t1); t += 60)
                {
                    mx = std::max(mx, CellAtt(F, l, t));
                }
                f << (fa ? "" : ",") << "\"" << JsonEsc(T.lk[l].id) << "\":" << Fmt(mx, 1);
                fa = false;
            }
            f << "}";
        }
        if (F.id == "P-28" || F.id == "P-29")
        {
            f << TruthTH(F); // [TH] label, TDM circuits, ACM switch counts
        }
        if (!F.notes.empty())
        {
            f << ",\"notes\":[";
            for (size_t i = 0; i < F.notes.size(); ++i)
            {
                f << (i ? "," : "") << "\"" << JsonEsc(F.notes[i]) << "\"";
            }
            f << "]";
        }
        f << TgTruthExtra(F); // [TG] C1 / C2 failing component
        f << "}";
        first = false;
    }
    for (const auto& s : truthBg)
    {
        f << (first ? "" : ",\n") << s;
        first = false;
    }
    f << "\n]\n";
}

} // namespace mwu

// ------------------------------------------------------------------------------------------
// High fidelity: receive-side error model driven by the RF state of the link direction
// ------------------------------------------------------------------------------------------
namespace ns3
{

class MwRxErrorModel : public ErrorModel
{
  public:
    static TypeId GetTypeId()
    {
        static TypeId tid = TypeId("ns3::MwRxErrorModel")
                                .SetParent<ErrorModel>()
                                .SetGroupName("Network")
                                .AddConstructor<MwRxErrorModel>();
        return tid;
    }

    MwRxErrorModel()
    {
        m_uv = CreateObject<UniformRandomVariable>();
    }

    const double* m_per = nullptr;
    Ptr<UniformRandomVariable> m_uv;
    uint64_t m_drops = 0;

  private:
    bool DoCorrupt(Ptr<Packet>) override
    {
        double q = m_per ? *m_per : 0.0;
        if (q <= 0)
        {
            return false;
        }
        bool d = q >= 1.0 || m_uv->GetValue() < q;
        if (d)
        {
            ++m_drops;
        }
        return d;
    }

    void DoReset() override
    {
    }
};

NS_OBJECT_ENSURE_REGISTERED(MwRxErrorModel);

} // namespace ns3

namespace mwu
{
using ns3::Ptr;

static void CountTx(uint64_t* ctr, Ptr<const ns3::Packet> p)
{
    *ctr += p->GetSize();
}

static void CountRx(uint64_t* ctr, Ptr<const ns3::Packet> p, const ns3::Address&)
{
    *ctr += 1;
}

class HighNet
{
  public:
    Engine& E;
    double rs;
    uint32_t pkt;
    ns3::NodeContainer nodes;
    std::vector<Ptr<ns3::PointToPointNetDevice>> dev[2];
    std::vector<uint32_t> ifx[2];
    std::vector<double> perRx[2]; // [0] device at a (receives dir 1), [1] device at b (receives dir 0)
    std::vector<uint64_t> txBytes[2];
    std::vector<double> rateSet[2];
    std::vector<char> ifUp;
    std::vector<ns3::Ipv4Address> loop;
    std::vector<Ptr<ns3::MwRxErrorModel>> em;

    struct HFlow
    {
        int src = -1, dst = -1, site = -1;
        bool down = true;
        Ptr<ns3::Socket> sock;
        double carry = 0;
        int vpn = -1;     // P-1 rework: VPN index (core flow = -1)
        bool tcp = false; // P-1 rework: carried over TCP (OnOff-like rate-driven sender into a TCP socket)
        // realism v1 (0.4): ns-3 closed this flow's TCP connection (data retries exhausted after an
        // outage, connect failed, reset); it is reopened once the route is back
        bool dead = false;
        uint32_t gen = 0; // socket generation: callbacks of a replaced socket are ignored
        // step 2 (TCP reopen backoff): earliest second of the next reopen and the failed reopens in a row
        // (2, 4, ... 64 s after consecutive failures; reset when a connection is established)
        int64_t nextTry = 0;
        int tries = 0;
    };
    uint64_t appDrops = 0; // TCP: bytes the application could not hand to a full send buffer (packets)
    // realism v1 (0.4): TCP connection bookkeeping (high fidelity, manifest traffic block)
    uint64_t tcpClosed = 0;     // connections ns-3 closed or failed to open
    uint64_t tcpReconnects = 0; // connections reopened after the route came back
    uint64_t tcpDownDrops = 0;  // packets the application offered while its connection was down (not sent)
    // step 2 (phantom loop): packets of a flow whose source and destination are in different connected
    // components this second (not sent: global routing would bounce them between stub default routes)
    uint64_t splitDrops = 0;

    // P-1 rework: deterministic TCP/UDP choice per flow
    bool UseTcp(uint64_t a, uint64_t b) const
    {
        if (E.cfg.legacy || E.cfg.tcpShare <= 0)
        {
            return false;
        }
        double u = static_cast<double>(mwu::HashSeed(E.cfg.seed, RK_VPN, 1000 + a, b) % 1000000ULL) / 1e6;
        return u < E.cfg.tcpShare;
    }

    void Open(size_t i)
    {
        using namespace ns3;
        HFlow& f = fl[i];
        if (f.tcp)
        {
            f.sock = Socket::CreateSocket(nodes.Get(f.src), TcpSocketFactory::GetTypeId());
            f.sock->Bind();
            WatchTcp(i);
            // TCP sends its SYN on Connect: defer it to t = 0 inside the run (objects are
            // initialised by Simulator::Run; connecting from Build() crashes in the traffic layer)
            uint32_t gen = f.gen;
            Simulator::Schedule(Seconds(0.0), [this, i, gen]() { ConnectTcp(i, gen); });
        }
        else
        {
            f.sock = Socket::CreateSocket(nodes.Get(f.src), UdpSocketFactory::GetTypeId());
            f.sock->Bind();
            f.sock->Connect(InetSocketAddress(loop[f.dst], 9));
        }
    }

    // realism v1 (0.4): ns-3 aborts a TCP connection after DataRetries RTO expiries (an outage longer
    // than about a minute) and never reopens it, so after R-1 the faulted path carried 0.05-0.69 Mbit/s
    // for 3 h at high fidelity against 4.3-8.7 at low.  The close / connect-failed callbacks mark the
    // flow down; ApplySecond reopens it (new socket + connect) once source and destination are connected
    // again over links in routing (Components).
    void WatchTcp(size_t i)
    {
        using namespace ns3;
        uint32_t gen = fl[i].gen;
        Callback<void, Ptr<Socket>> down([this, i, gen](Ptr<Socket>) { TcpDown(i, gen); });
        Callback<void, Ptr<Socket>> up([this, i, gen](Ptr<Socket>) {
            if (i < fl.size() && fl[i].gen == gen)
            {
                fl[i].tries = 0; // step 2: connection established, the reopen backoff starts over
            }
        });
        fl[i].sock->SetConnectCallback(up, down);
        fl[i].sock->SetCloseCallbacks(down, down);
    }

    // called from inside the socket (only a flag here: the socket must not be released in its own call)
    void TcpDown(size_t i, uint32_t gen)
    {
        if (i < fl.size() && fl[i].gen == gen && !fl[i].dead)
        {
            fl[i].dead = true;
            ++tcpClosed;
        }
    }

    void ConnectTcp(size_t i, uint32_t gen)
    {
        HFlow& f = fl[i];
        if (f.gen != gen)
        {
            return;
        }
        if (f.sock->Connect(ns3::InetSocketAddress(loop[f.dst], 10)) < 0 && !f.dead)
        {
            f.dead = true; // no route at connect time: retried by ApplySecond
            ++tcpClosed;
        }
    }

    // is the route back: connected components over the links whose interfaces are up this second (ifUp =
    // the engine's routeUp, set at the top of ApplySecond).  Not ns-3's own RouteOutput: global routing gives
    // every stub node (one up link) a default route, so a leaf, or an island cut off by a fault, always
    // "has a route" (R-1 smoke case: 43 and 50 defaulted to each other) and a reopen every 189 s (SYN
    // retries) would loop for the whole outage.
    void Components()
    {
        const size_t N = E.T.ne.size();
        comp.assign(N, -1);
        std::vector<int> st;
        int c = 0;
        for (size_t s = 0; s < N; ++s)
        {
            if (comp[s] >= 0)
            {
                continue;
            }
            comp[s] = c;
            st.assign(1, static_cast<int>(s));
            while (!st.empty())
            {
                int x = st.back();
                st.pop_back();
                for (int l : E.T.ne[x].links)
                {
                    int y = E.T.lk[l].a == x ? E.T.lk[l].b : E.T.lk[l].a;
                    if (ifUp[l] && comp[y] < 0)
                    {
                        comp[y] = c;
                        st.push_back(y);
                    }
                }
            }
            ++c;
        }
    }

    std::vector<int> comp; // realism v1 (0.4): component of each NE over the links in routing (this second)

    // replace a closed TCP socket (outside its own call stack: the old one is released here) and connect
    void Reopen(size_t i)
    {
        using namespace ns3;
        HFlow& f = fl[i];
        ++f.gen;
        f.sock = Socket::CreateSocket(nodes.Get(f.src), TcpSocketFactory::GetTypeId());
        f.sock->Bind();
        WatchTcp(i);
        f.dead = false;
        ++tcpReconnects;
        ConnectTcp(i, f.gen);
    }

    std::vector<HFlow> fl;
    std::vector<uint64_t> rxPk;
    uint64_t sent = 0;
    int recomputes = 0;

    explicit HighNet(Engine& e)
        : E(e)
    {
        rs = std::max(1.0, e.cfg.rateScale);
        pkt = std::max<uint32_t>(64, e.cfg.pktSize);
    }

    void Build()
    {
        using namespace ns3;
        const size_t N = E.T.ne.size(), L = E.T.lk.size();
        if (L > 16000)
        {
            Die("high fidelity supports at most 16000 links (address plan)");
        }
        nodes.Create(N);
        InternetStackHelper st;
        st.Install(nodes);
        PointToPointHelper p2p;
        p2p.SetChannelAttribute("Delay", TimeValue(MicroSeconds(100)));
        p2p.SetQueue("ns3::DropTailQueue<Packet>", "MaxSize", StringValue("100p"));
        Ipv4AddressHelper ip;
        for (int s = 0; s < 2; ++s)
        {
            dev[s].resize(L);
            ifx[s].resize(L);
            perRx[s].assign(L, 0.0);
            txBytes[s].assign(L, 0);
            rateSet[s].assign(L, -1.0);
        }
        ifUp.assign(L, 1);
        for (size_t l = 0; l < L; ++l)
        {
            const Lk& Lk_ = E.T.lk[l];
            NetDeviceContainer d = p2p.Install(nodes.Get(Lk_.a), nodes.Get(Lk_.b));
            dev[0][l] = DynamicCast<PointToPointNetDevice>(d.Get(0));
            dev[1][l] = DynamicCast<PointToPointNetDevice>(d.Get(1));
            std::ostringstream base;
            base << "10." << ((l >> 6) & 255) << '.' << ((l & 63) * 4) << ".0";
            ip.SetBase(base.str().c_str(), "255.255.255.252");
            Ipv4InterfaceContainer ic = ip.Assign(d);
            E.TfHighQueues(d, static_cast<int>(l)); // [TF] 9.2
            ifx[0][l] = ic.Get(0).second;
            ifx[1][l] = ic.Get(1).second;
            nodes.Get(Lk_.a)->GetObject<Ipv4>()->SetMetric(ifx[0][l], static_cast<uint16_t>(Lk_.weight));
            nodes.Get(Lk_.b)->GetObject<Ipv4>()->SetMetric(ifx[1][l], static_cast<uint16_t>(Lk_.weight));
            for (int s = 0; s < 2; ++s)
            {
                Ptr<MwRxErrorModel> m = CreateObject<MwRxErrorModel>();
                m->m_per = &perRx[s][l];
                m->m_uv->SetStream(static_cast<int64_t>(mwu::HashSeed(E.cfg.seed, RK_PACKET, l, s) % 1000000000ULL));
                dev[s][l]->SetReceiveErrorModel(m);
                em.push_back(m);
                dev[s][l]->TraceConnectWithoutContext("PhyTxEnd", MakeBoundCallback(&CountTx, &txBytes[s][l]));
                E.TfHighDevice(dev[s][l], s, static_cast<int>(l)); // [TF] 9.1 payload counter
            }
        }
        // per-NE /32 service address on the loopback, injected into global routing (survives link loss)
        loop.resize(N);
        for (size_t n = 0; n < N; ++n)
        {
            uint32_t v = static_cast<uint32_t>(n + 1);
            std::ostringstream a;
            a << "172." << (16 + ((v >> 16) & 15)) << '.' << ((v >> 8) & 255) << '.' << (v & 255);
            loop[n] = Ipv4Address(a.str().c_str());
            Ptr<Ipv4> ipv4 = nodes.Get(n)->GetObject<Ipv4>();
            ipv4->AddAddress(0, Ipv4InterfaceAddress(loop[n], Ipv4Mask("255.255.255.255")));
            Ptr<GlobalRouter> gr = nodes.Get(n)->GetObject<GlobalRouter>();
            if (gr)
            {
                gr->InjectRoute(loop[n], Ipv4Mask("255.255.255.255"));
            }
        }
        Ipv4GlobalRoutingHelper::PopulateRoutingTables();
        rxPk.assign(N, 0);
        if (!E.cfg.legacy)
        {
            // TCP segments carry the same payload as the UDP packets (default MSS is 536 B)
            ns3::Config::SetDefault("ns3::TcpSocket::SegmentSize", UintegerValue(pkt));
            E.TfHighTcp(rs, pkt); // [TF] 9.2 RTO for scaled time
        }
        PacketSinkHelper sink("ns3::UdpSocketFactory", InetSocketAddress(Ipv4Address::GetAny(), 9));
        for (size_t n = 0; n < N; ++n)
        {
            ApplicationContainer a = sink.Install(nodes.Get(n));
            a.Start(Seconds(0));
            a.Get(0)->TraceConnectWithoutContext("Rx", MakeBoundCallback(&CountRx, &rxPk[n]));
            if (!E.cfg.legacy)
            {
                PacketSinkHelper tsink("ns3::TcpSocketFactory", InetSocketAddress(Ipv4Address::GetAny(), 10));
                ApplicationContainer ta = tsink.Install(nodes.Get(n));
                ta.Start(Seconds(0));
                ta.Get(0)->TraceConnectWithoutContext("Rx", MakeBoundCallback(&CountRx, &rxPk[n]));
            }
        }
        for (size_t s = 0; s < N; ++s)
        {
            const Ne& ne = E.T.ne[s];
            if (ne.isCore || ne.core < 0)
            {
                continue;
            }
            for (int dn = 0; dn < 2; ++dn)
            {
                HFlow f;
                f.site = static_cast<int>(s);
                f.down = dn == 0;
                f.src = f.down ? ne.core : static_cast<int>(s);
                f.dst = f.down ? static_cast<int>(s) : ne.core;
                f.tcp = UseTcp(static_cast<uint64_t>(s), static_cast<uint64_t>(dn));
                fl.push_back(f);
                Open(fl.size() - 1); // same socket creation order as before (open, then the next flow)
            }
        }
        for (size_t v = 0; v < E.vpns.size(); ++v)
        {
            for (int dir = 0; dir < 2; ++dir)
            {
                HFlow f;
                f.vpn = static_cast<int>(v);
                f.site = E.vpns[v].src;
                f.down = dir == 1;
                f.src = dir == 0 ? E.vpns[v].src : E.vpns[v].dst;
                f.dst = dir == 0 ? E.vpns[v].dst : E.vpns[v].src;
                f.tcp = UseTcp(1000000 + v, static_cast<uint64_t>(dir));
                fl.push_back(f);
                Open(fl.size() - 1);
            }
        }
    }

    void Send(size_t i)
    {
        HFlow& f = fl[i];
        if (f.tcp)
        {
            if (f.dead)
            {
                ++tcpDownDrops; // realism v1 (0.4): connection closed, waiting for the route; nothing sent
                return;
            }
            if (f.sock->GetTxAvailable() < pkt)
            {
                ++appDrops; // TCP is backed off (loss or full pipe): the application's data waits / is shed
                return;
            }
            // realism v1 (0.4): count only what the socket accepted (a send on a closed socket fails)
            if (f.sock->Send(ns3::Create<ns3::Packet>(pkt)) >= 0)
            {
                ++sent;
            }
            else
            {
                ++tcpDownDrops;
            }
            return;
        }
        f.sock->Send(ns3::Create<ns3::Packet>(pkt));
        ++sent;
    }

    // apply the engine state of second t to the packet layer and schedule the second's packets
    void ApplySecond(int64_t t)
    {
        using namespace ns3;
        bool changed = false;
        const Overlay& ov = E.ov;
        for (size_t l = 0; l < E.T.lk.size(); ++l)
        {
            const Lk& L = E.T.lk[l];
            const LinkSt& s = E.ls[l];
            bool up = s.routeUp;
            if (up != static_cast<bool>(ifUp[l]))
            {
                Ptr<Ipv4> ia = nodes.Get(L.a)->GetObject<Ipv4>();
                Ptr<Ipv4> ib = nodes.Get(L.b)->GetObject<Ipv4>();
                if (up)
                {
                    ia->SetUp(ifx[0][l]);
                    ib->SetUp(ifx[1][l]);
                }
                else
                {
                    ia->SetDown(ifx[0][l]);
                    ib->SetDown(ifx[1][l]);
                }
                ifUp[l] = up;
                changed = true;
            }
            for (int d = 0; d < 2; ++d)
            {
                double bps = std::max(1000.0, s.cap[d] * 1e6 / rs);
                if (std::fabs(bps - rateSet[d][l]) > 1e-6 * bps)
                {
                    dev[d][l]->SetDataRate(DataRate(static_cast<uint64_t>(bps)));
                    rateSet[d][l] = bps;
                }
            }
            // receive side: device at b receives dir 0, device at a receives dir 1
            double pB = s.cap[0] > 0 ? s.per[0] : 1.0;
            pB = 1.0 - (1.0 - pB) * (1.0 - ov.neLoss[L.b]);
            double pA = s.cap[1] > 0 ? s.per[1] : 1.0;
            pA = 1.0 - (1.0 - pA) * (1.0 - ov.neLoss[L.a]);
            if (ov.lkBlackhole[l])
            {
                pA = pB = 1.0;
            }
            perRx[1][l] = pB;
            perRx[0][l] = pA;
        }
        if (changed || E.routeDirty)
        {
            Ipv4GlobalRoutingHelper::RecomputeRoutingTables();
            ++recomputes;
            E.routeDirty = false;
            ++E.routeChanges;
        }
        bool compDone = false; // realism v1 (0.4): components computed at most once per second, only if needed
        for (size_t i = 0; i < fl.size(); ++i)
        {
            HFlow& f = fl[i];
            double dem;
            bool ok;
            if (f.vpn >= 0)
            {
                dem = E.VpnDemand(static_cast<size_t>(f.vpn), !f.down, t);
                E.vpnOffered += dem;
                ok = !ov.neOff[f.src] && !ov.neOff[f.dst] && !ov.nePort[f.src] && !ov.nePort[f.dst] &&
                     !E.TgVpnCutAt(static_cast<size_t>(f.vpn), true); // [TG] C2 (source-side at high fidelity)
            }
            else
            {
                dem = E.Demand(f.site, t, f.down);
                E.offeredSum += dem;
                int core = f.down ? f.src : f.dst;
                ok = !ov.neOff[f.site] && !ov.neOff[core] && !ov.nePort[f.site] && !ov.nePort[core] &&
                     !ov.neOverlayCut[f.site];
            }
            if (f.tcp && f.dead && ok)
            {
                if (!compDone)
                {
                    Components();
                    compDone = true;
                }
                if (comp[f.src] == comp[f.dst] && t >= f.nextTry)
                {
                    Reopen(i); // realism v1 (0.4): the route is back, reopen the closed TCP connection
                    // step 2: back off if this reopen fails too (2, 4, ... 64 s; tries reset on connect)
                    f.nextTry = t + (int64_t{1} << std::min(6, f.tries + 1));
                    ++f.tries;
                }
            }
            if (!ok || dem <= 0)
            {
                continue;
            }
            dem *= (1.0 - ov.neLoss[f.src]);
            double bytes = dem * 1e6 / 8.0 / rs + f.carry;
            uint64_t n = static_cast<uint64_t>(bytes / pkt);
            f.carry = bytes - static_cast<double>(n) * pkt;
            if (!E.cfg.legacy && n > 0)
            {
                // step 2 (phantom loop): source and destination cut apart -> nothing can arrive; global routing
                // would still forward the packets along stub default routes (R-1 smoke: 43 <-> 50 at high only)
                if (!compDone)
                {
                    Components();
                    compDone = true;
                }
                if (comp[f.src] != comp[f.dst])
                {
                    if (f.tcp)
                    {
                        tcpDownDrops += n;
                    }
                    else
                    {
                        splitDrops += n;
                    }
                    continue;
                }
            }
            for (uint64_t j = 0; j < n; ++j)
            {
                Simulator::Schedule(Seconds((j + 0.5) / static_cast<double>(n)), &HighNet::Send, this, i);
            }
        }
    }

    // byte counters of the second that just ended -> per link-direction throughput (real units)
    void Collect()
    {
        for (size_t l = 0; l < E.T.lk.size(); ++l)
        {
            for (int d = 0; d < 2; ++d)
            {
                E.ls[l].tput[d] = static_cast<double>(txBytes[d][l]) * 8.0 / 1e6 * rs;
                txBytes[d][l] = 0;
            }
        }
        E.TfHighCollect(rs); // [TF] 9.1
    }

    uint64_t Received() const
    {
        uint64_t s = 0;
        for (auto x : rxPk)
        {
            s += x;
        }
        return s;
    }

    uint64_t Drops() const
    {
        uint64_t s = 0;
        for (auto& m : em)
        {
            s += m->m_drops;
        }
        return s;
    }
};

// ------------------------------------------------------------------------------------------
// Engine: loop, power, finish, manifest
// ------------------------------------------------------------------------------------------
static void UpdateNePower(Engine& E, int64_t t, int slot)
{
    for (size_t n = 0; n < E.ns.size(); ++n)
    {
        NeSt& s = E.ns[n];
        bool off = E.ov.neOff[n];
        if (off && !s.prevOff)
        {
            s.evPower = E.ov.neGasp[n] ? 1 : -1; // a non-silent outage reports a power-up on return
        }
        if (!off && s.prevOff)
        {
            if (s.evPower > 0)
            {
                E.TePowerUp(static_cast<int>(n), t); // [TE] 6.4 (old: Raise now)
            }
            s.evPower = -1;
            // NE re-sync after power-up: alarms that were open when it died are cleared now
            for (int c : s.rxCds)
            {
                CD& x = E.cd[c];
                E.FsmReset(x.fLof, t);
                E.FsmReset(x.fRsl, t);
                E.FsmReset(x.fMse, t);
                E.FsmReset(x.fXpi, t);
                E.FsmReset(x.fUnit, t);
            }
            for (auto& f : s.fNe)
            {
                E.FsmReset(f, t);
            }
            for (int l : E.T.ne[n].links)
            {
                int side = E.T.lk[l].a == static_cast<int>(n) ? 0 : 1;
                E.FsmReset(E.ls[l].fPort[side], t);
                E.FsmReset(E.ls[l].fRem[side], t);
                E.FsmReset(E.ls[l].fMc[side], t);
            }
        }
        if (!off)
        {
            ++s.powered[slot];
        }
        s.prevOff = off;
    }
}

void Engine::Step(int64_t t)
{
    if (high && t > 0)
    {
        high->Collect();
        AccumulateEth(t - 1, static_cast<int>(((t - 1) / 900) % 2));
    }
    int bin = static_cast<int>(t / 900);
    int slot = bin % 2;
    if (t % 900 == 0)
    {
        StartBin(bin);
    }
    ov.Reset();
    ApplyBackground(t);
    TgPreStep(t); // [TG] per-second C1/C2 overlays and 2.3 flaps
    ThBackground(t); // [TH] C4b chronic ACM-storm background (no-op when off)
    for (auto& f : faults)
    {
        if (Active(f, t))
        {
            ApplyFault(f, t);
        }
    }
    TdApply(t); // [TD] 5.1 spontaneous / 5.2 chronic background events
    TeApply(t); // [TE] 6.4 background power cycles and boot phase, 6.6 mode=comm
    const double phiD = std::exp(-1.0 / std::max(1.0, C.demandTau));
    const double qD = std::sqrt(1 - phiD * phiD);
    for (auto& s : ns)
    {
        s.demZ = phiD * s.demZ + qD * s.rngDemand.Normal();
    }
    if (!cfg.legacy)
    {
        const double phiS = std::exp(-1.0 / std::max(1.0, C.slowTau));
        const double qS = std::sqrt(1 - phiS * phiS);
        for (auto& s : ns)
        {
            s.demS = phiS * s.demS + qS * s.rngShape.Normal();
        }
    }
    UpdateNePower(*this, t, slot);
    TaStepLinks(t); // [TA] link-shared wander, per-carrier factors, one-sided class (no-op when off)
    StepRF(t, slot);
    TdPostRF(t); // [TD] 5.5 physically triggered radio keys
    StepLinks(t);
    StepReach(t);
    StepNeAlarms(t);
    bool routeChanged = routeDirty; // for the orig_state export: the traffic step below clears it
    if (!high)
    {
        StepTrafficLow(t);
        AccumulateEth(t, slot);
    }
    else
    {
        if (routeDirty)
        {
            RouteVpns(t); // path history only; packets follow ns-3 global routing (same weights)
        }
        high->ApplySecond(t);
    }
    if (cfg.emitOrigState)
    {
        OrigStep(t, routeChanged);
    }
    if (cfg.emit1s)
    {
        for (size_t n = 0; n < ns.size(); ++n)
        {
            fDbgNe << Epoch(t) << ',' << T.ne[n].id << ',' << (ov.neOff[n] ? 0 : 1) << ',' << (ns[n].fwd ? 1 : 0) << ','
                   << (ns[n].reach ? 1 : 0) << '\n';
        }
    }
    if (t >= 909 && (t - 9) % 900 == 0)
    {
        int k = static_cast<int>((t - 9) / 900) - 1;
        if (k < nBins)
        {
            WriteBin(k);
        }
    }
    if (t + 1 < simS)
    {
        ns3::Simulator::Schedule(ns3::Seconds(1), &Engine::Step, this, t + 1);
    }
    else
    {
        ns3::Simulator::Schedule(ns3::Seconds(1), &Engine::FinalTick, this);
    }
    if ((t + 1) % 3600 == 0)
    {
        double w = std::chrono::duration<double>(std::chrono::steady_clock::now() - wall0).count();
        std::cout << "[MWU] simulated " << (t + 1) / 3600 << " h, wall " << Fmt(w, 1) << " s" << std::endl;
    }
}

void Engine::FinalTick()
{
    if (high)
    {
        high->Collect();
        AccumulateEth(simS - 1, static_cast<int>(((simS - 1) / 900) % 2));
    }
}

void Engine::Finish()
{
    if (!vpns.empty())
    {
        // P-1 rework: the VPN inventory (paths over time are in vpn_paths.csv)
        std::ofstream fv(cfg.outDir + "/vpns.csv");
        fv << "vpn_id,src,dst,static_hops,kind,share\n";
        for (const auto& v : vpns)
        {
            fv << v.id << ',' << T.ne[v.src].id << ',' << T.ne[v.dst].id << ',' << v.hops << ',' << v.kind << ','
               << Fmt(v.share, 4) << '\n';
        }
    }
    // flush the G.826 availability pipelines (pending seconds keep the current state)
    for (auto& c : cd)
    {
        for (auto& p : c.pend)
        {
            RadioAcc& A = c.acc[p.slot];
            if (!c.unavail)
            {
                ++A.ses;
                ++A.es;
            }
            else
            {
                ++A.uas;
            }
        }
        c.pend.clear();
    }
    for (int k = lastWritten + 1; k < nBins; ++k)
    {
        WriteBin(k);
    }
    fRadio.close();
    fEth.close();
    // reach intervals still open at the end
    for (size_t n = 0; n < ns.size(); ++n)
    {
        if (!ns[n].reach && ns[n].unreachSince >= 0)
        {
            reach.emplace_back(static_cast<int>(n), ns[n].unreachSince, simS);
        }
    }
    std::ofstream fr(cfg.outDir + "/reach.csv");
    fr << "ne_id,t_from,t_to\n";
    std::sort(reach.begin(), reach.end(), [](const auto& a, const auto& b) { return std::get<1>(a) < std::get<1>(b); });
    for (auto& r : reach)
    {
        fr << T.ne[std::get<0>(r)].id << ',' << Epoch(std::get<1>(r)) << ',' << Epoch(std::get<2>(r)) << '\n';
    }
    std::vector<size_t> ix(events.size());
    for (size_t i = 0; i < ix.size(); ++i)
    {
        ix[i] = i;
    }
    std::stable_sort(ix.begin(), ix.end(), [&](size_t a, size_t b) { return events[a].raised < events[b].raised; });
    std::ofstream fe(cfg.outDir + "/events.csv");
    fe << "ne_id,link_id,carrier,alarm_key,raised,cleared,state\n";
    for (size_t i : ix)
    {
        const Event& e = events[i];
        std::string key = e.key >= 0 ? kAlarmKeys[e.key] : e.keyStr;
        if (!e.keyStr.empty())
        {
            key = e.keyStr;
        }
        std::string state = e.instant ? "EVENT" : (e.cleared >= 0 ? "CLEARED" : "RAISED");
        fe << T.ne[e.ne].id << ',' << (e.link >= 0 ? T.lk[e.link].id : "") << ','
           << (e.car > 0 ? std::to_string(e.car) : "") << ',' << key << ',' << Epoch(e.raised) << ','
           << (!e.instant && e.cleared >= 0 ? std::to_string(Epoch(e.cleared)) : "") << ',' << state << '\n';
    }
    TdTruth(); // [TD] 5.1 / 5.2 background events in truth
    WriteTruth();
    if (cfg.emit1s)
    {
        fDbgRf.close();
        fDbgEth.close();
        fDbgNe.close();
    }
    if (cfg.emitOrigState)
    {
        orig.fNe.close();
        orig.fLk.close();
        orig.fCd.close();
        orig.fLd.close();
        orig.fFlow.close();
    }
}

// realism steps implemented in this build (manifest realism.steps; the writer gates Phase 1 items on them).
// Phase 0: 0.1 0.3-0.7; Phase 1: 1.2 (writer EMS delay), 4.1-4.4 and 4.8
// (device inventory, simulator), 4.5 (device-aware alarm names, writer), 5.3/5.4/5.6 (background devices,
// config backup sequence, holdover companions).
static const char* kRealismSteps =
    "\"0.1\",\"0.3\",\"0.4\",\"0.5\",\"0.6\",\"0.7\",\"1.2\",\"4.1\",\"4.2\",\"4.3\",\"4.4\",\"4.5\",\"4.8\","
    "\"5.3\",\"5.4\",\"5.6\",\"6.2\",\"7.1\",\"7.2\",\"7.3\""
    ",\"2.1\",\"2.4\",\"2.7\",\"2.9\",\"6.3\"" // [TA] realism v2 track TA
    ",\"2.2\",\"2.6\",\"2.8\",\"2.8u\",\"3.3\",\"3.4\"" // [TB] track TB
    ",\"2.5\",\"2.10\",\"3.1\",\"3.2\",\"4.9\"" // [TC]
    ",\"1.1\",\"5.1\",\"5.2\",\"5.5\",\"5.7\"" // [TD]
    ",\"6.4\",\"6.5\",\"6.6\",\"6.7\",\"6.8\",\"6.9\"" // [TE]
    ",\"6.10\",\"7.4\",\"7.5\",\"7.6\",\"9.1\",\"9.2\"" // [TF]
    ",\"2.3\",\"6.1\",\"6.11\",\"C1\",\"C2\"" // [TG]
    ",\"C3\",\"C4\",\"C4b\"" // [TH] C3 C4 C4b
    ",\"1.3\",\"4.7\"" // [TW] writer-only steps (clear masking per style, Network B 2 x 1+0)
    ",\"10.10\""; // [TM] 10.10 radio-scope background keys need a radio link end

// [INT] realism steps that --realismSkip cannot turn off: the Phase 0 / Phase 1 simulator steps are gated by !legacy
// only, so skipping one would leave its behaviour on; the run
// stops instead (exit code 2), as for an unknown id.  Every other id of kRealismSteps is switchable: a RealismOn("<id>")
// in this source, or a writer-side step that follows manifest realism.steps (1.2, 1.3, 4.5, 4.7, 7.1).
static const char* kRealismFixed =
    "\"0.1\",\"0.3\",\"0.4\",\"0.5\",\"0.6\",\"0.7\",\"4.1\",\"4.2\",\"4.3\",\"4.4\",\"4.8\",\"5.3\",\"5.4\",\"5.6\","
    "\"6.2\",\"7.2\",\"7.3\"";

// [INT] the ids of a quoted list such as kRealismSteps ("0.1","0.3",...)
static std::vector<std::string> RealismIds(const char* list)
{
    std::vector<std::string> out;
    const std::string all = list;
    size_t i = all.find('"');
    while (i != std::string::npos)
    {
        const size_t j = all.find('"', i + 1);
        if (j == std::string::npos)
        {
            break;
        }
        out.push_back(all.substr(i + 1, j - i - 1));
        i = all.find('"', j + 1);
    }
    return out;
}

// [INT] switchable = compiled (kRealismSteps) and not fixed (kRealismFixed)
static bool RealismSwitchable(const std::string& id)
{
    const std::vector<std::string> all = RealismIds(kRealismSteps), fixed = RealismIds(kRealismFixed);
    return std::find(all.begin(), all.end(), id) != all.end() && std::find(fixed.begin(), fixed.end(), id) == fixed.end();
}

void Engine::WriteManifest(double wallS)
{
    std::ofstream f(cfg.outDir + "/manifest.json");
    std::map<std::string, int> filledL, filledN;
    int nRadio = 0, nCarTot = 0;
    for (auto& L : T.lk)
    {
        for (auto& x : L.filled)
        {
            ++filledL[x];
        }
        nRadio += L.isRadio;
        nCarTot += L.nCar;
    }
    for (auto& n : T.ne)
    {
        for (auto& x : n.filled)
        {
            ++filledN[x];
        }
    }
    const char* gh = std::getenv("MW_GIT_HASH");
    std::map<std::string, int> evCount;
    for (auto& e : events)
    {
        ++evCount[e.key >= 0 && e.keyStr.empty() ? kAlarmKeys[e.key] : e.keyStr];
    }
    f << "{\n";
    f << " \"simulator\":\"" << kVersion << "\",\n";
    f << " \"binary\":\"" << JsonEsc(cfg.binary) << "\",\n";
    f << " \"git_hash\":\"" << (gh ? JsonEsc(gh) : "unknown") << "\",\n";
    f << " \"fidelity\":\"" << cfg.fidelity << "\",\n";
    f << " \"seed\":" << cfg.seed << ",\n";
    f << " \"sim_hours\":" << cfg.simHours << ",\n";
    f << " \"sim_seconds\":" << simS << ",\n";
    f << " \"n_bins\":" << nBins << ",\n";
    f << " \"start_epoch\":" << cfg.startEpoch << ",\n";
    f << " \"background\":" << cfg.background << ",\n";
    f << " \"rate_scale\":" << cfg.rateScale << ",\n";
    f << " \"pkt_size\":" << cfg.pktSize << ",\n";
    f << " \"emit1s\":" << cfg.emit1s << ",\n";
    f << " \"faults\":\"" << JsonEsc(cfg.faults) << "\",\n";
    f << " \"n_faults\":" << faults.size() << ",\n";
    f << " \"calib\":" << C.ManifestJson() << ",\n";
    f << " \"topology\":{\"file\":\"" << JsonEsc(T.file) << "\",\"name\":\"" << JsonEsc(T.metaName) << "\",\"set\":\""
      << JsonEsc(T.metaSet) << "\",\"n_devices\":" << T.ne.size() << ",\"n_links\":" << T.lk.size()
      << ",\"n_radio_links\":" << nRadio << ",\"n_carriers\":" << nCarTot << ",\"cores\":[";
    for (size_t i = 0; i < T.cores.size(); ++i)
    {
        f << (i ? "," : "") << T.ne[T.cores[i]].id;
    }
    f << "],\"link_fields_filled\":{";
    bool fst = true;
    for (auto& kv : filledL)
    {
        f << (fst ? "" : ",") << "\"" << kv.first << "\":" << kv.second;
        fst = false;
    }
    f << "},\"node_fields_filled\":{";
    fst = true;
    for (auto& kv : filledN)
    {
        f << (fst ? "" : ",") << "\"" << kv.first << "\":" << kv.second;
        fst = false;
    }
    f << "},\"notes\":[";
    for (size_t i = 0; i < T.notes.size(); ++i)
    {
        f << (i ? "," : "") << "\"" << JsonEsc(T.notes[i]) << "\"";
    }
    f << "]},\n";
    f << " \"alarm_keys\":{\"source\":\"" << (cfg.alarmCatalog.empty() ? "provisional table in mw-unified.cc" : JsonEsc(cfg.alarmCatalog))
      << "\",\"missing_in_catalog\":[";
    for (size_t i = 0; i < catalogMissing.size(); ++i)
    {
        f << (i ? "," : "") << "\"" << kAlarmKeys[catalogMissing[i]] << "\"";
    }
    f << "],\"counts\":{";
    fst = true;
    for (auto& kv : evCount)
    {
        f << (fst ? "" : ",") << "\"" << JsonEsc(kv.first) << "\":" << kv.second;
        fst = false;
    }
    f << "}},\n";
    f << " \"traffic\":{\"demand_scale\":" << Fmt(demandScale, 4) << ",\"offered_mbit\":" << Fmt(offeredSum, 1) << ",\"route_recomputes\":" << routeChanges;
    if (high)
    {
        f << ",\"packets_sent\":" << high->sent << ",\"packets_received\":" << high->Received()
          << ",\"error_model_drops\":" << high->Drops() << ",\"ns3_routing_recomputes\":" << high->recomputes;
    }
    else
    {
        f << ",\"delivered_mbit\":" << Fmt(deliveredSum, 1);
    }
    if (!cfg.legacy)
    {
        // P-1 rework
        f << ",\"model\":\"p1-2026-11-05\",\"vpn_count\":" << vpns.size() << ",\"vpn_share\":" << Fmt(cfg.vpnShare, 3)
          << ",\"vpn_offered_mbit\":" << Fmt(vpnOffered, 1);
        if (high)
        {
            f << ",\"tcp_share\":" << Fmt(cfg.tcpShare, 3) << ",\"tcp_app_drops_pkts\":" << high->appDrops
              << ",\"tcp_closed\":" << high->tcpClosed << ",\"tcp_reconnects\":" << high->tcpReconnects
              << ",\"tcp_down_drops_pkts\":" << high->tcpDownDrops // realism v1 (0.4) packet counters
              << ",\"split_drops_pkts\":" << high->splitDrops;     // step 2: flows cut apart (not sent)
        }
        else
        {
            f << ",\"vpn_delivered_mbit\":" << Fmt(vpnDelivered, 1);
        }
        f << TfManifest(); // [TF]
    }
    f << "},\n";
    if (!cfg.legacy)
    {
        // realism v1: the writer switches to its realism
        // behaviour only when this key exists.  ne_events_by_link: NE-scope background events carry one
        // radio link end (needs the catalog scopes, --alarmCatalog; false if they were not available).
        const bool byLink = !(cfg.background && !catScopeLoaded);
        // [TW] only the steps that are on: a writer-side step (1.2, 1.3, 4.3, 4.5, 4.7, 7.1, C3) then follows
        // --realismSkip like a simulator step; the skipped ones are listed in realism.skipped (absent when none)
        // [INT] realism.skipped is always written (empty when none) and realism.switchable lists the ids that
        // --realismSkip accepts (kRealismSteps minus kRealismFixed); the skip check reads the parsed set directly so
        // that every RealismOn call in this source has a literal id (pipeline bisect regex)
        std::string onSteps, offSteps, swSteps;
        for (const std::string& id : RealismIds(kRealismSteps))
        {
            std::string& dst = g_realismSkip.count(id) == 0 ? onSteps : offSteps;
            dst += (dst.empty() ? "\"" : ",\"") + id + "\"";
            if (RealismSwitchable(id))
            {
                swSteps += (swSteps.empty() ? "\"" : ",\"") + id + "\"";
            }
        }
        f << " \"realism\":{\"version\":1,\"steps\":[" << onSteps << "]"
          << ",\"skipped\":[" << offSteps << "],\"switchable\":[" << swSteps << "]" << ",\"ne_events_by_link\":"
          << (byLink ? "true" : "false")
          << ",\"config_columns\":[\"acm_mode\",\"atpc\",\"rsl_oor_dbm_a\",\"rsl_oor_dbm_z\",\"device_type_a\",\"device_type_z\"],"
          << "\"rsl_oor_threshold\":{\"tight\":"
          << oorTight << ",\"absolute\":" << oorAbs << ",\"share_tight\":" << Fmt(C.oorShareTight, 4) << "}";
        // Phase 1: device inventory provenance (4.1-4.4, 4.8 proxies)
        f << ",\"device_profiles\":{\"calib\":" << (C.devProfOk ? "true" : "false") << ",\"device_share_from\":\"" << C.devShareSource << "\",\"drawn_links\":" << T.devDrawn
          << ",\"given_links\":" << T.devGiven << ",\"config_drawn\":" << T.devCfgDrawn
          << ",\"carriers_over_ports_kept\":" << T.devCarOverPorts << ",\"trunk_bw_le14_excluded\":" << T.devBwTrunkFixed
          << ",\"nodes_filled\":" << T.devNodesFilled << ",\"proxies\":{";
        {
            bool first = true;
            for (const auto& kv : T.devProxy)
            {
                f << (first ? "" : ",") << "\"" << kv.first << "\":" << kv.second;
                first = false;
            }
        }
        f << "}}";
        // Phase 1 counters (5.3 device-scoped background, 5.4 sequences, 5.6 holdover companions)
        f << ",\"dcn_oob_fathers\":" << T.oobFathers; // Phase 1 6.2
        // [TC] 2.5 2.10 3.1 3.2 4.9 counters (deterministic, equal at both fidelities)
        f << ",\"tc\":{\"acm_fixed_links\":" << tcFixedLinks << ",\"atpc_links\":" << tcAtpcLinks
          << ",\"atpc_mean_range_db\":" << Fmt(tcAtpcCds ? tcAtpcRangeSum / tcAtpcCds : 0.0, 2)
          << ",\"fades_own\":" << tcFadesOwn << ",\"fades_cell\":" << tcFadesCell << ",\"fade_cells\":" << tcCells
          << ",\"fade_rate_rho\":" << Fmt(tcRho, 3) << ",\"fade_rate_slope\":" << Fmt(tcRateSlope, 3)
          << ",\"skip\":\"" << cfg.realismSkip << "\"}";
        f << TgManifest();                             // [TG] 6.1 / 2.3 / 6.11 counters
        f << ",\"wp5\":{\"device_split_keys\":" << C.keyDevShare.size() << ",\"bg_dropped\":" << bgDevDropped
          << ",\"bg_added\":" << bgDevAdded << ",\"sched_device_raises\":" << schedDev
          << ",\"config_sequence_steps\":" << C.seqSteps.size() << ",\"sequence_raises\":" << seqRaised
          << ",\"holdover_companion_keys\":" << C.holdComp.size() << ",\"holdover_companions\":" << holdCompRaised << "}";
        TdManifest(f); // [TD]
        // Phase 1: network PM gap events (7.3), INCOMPLETE_INTEGRITY share (7.2)
        f << ",\"wp7\":{\"network_gap_events\":" << netGapEvents << ",\"network_gap_mean_run_bins\":" << Fmt(C.netGapMeanRun, 1)
          << ",\"incomplete_integrity_share\":" << Fmt(C.incompleteShare, 4) << ",\"pm_columns\":[\"incomplete\"]}},\n";
    }
    f << " \"rows\":{\"pm_radio\":" << g_rowsRadio << ",\"pm_eth\":" << g_rowsEth << ",\"events\":" << events.size()
      << ",\"reach\":" << reach.size() << "},\n";
    f << " \"notes\":[\"t_end = end of the 15-min interval (UTC epoch s)\",\"side A = receiver/port at link end a\""
      << (simS % 900 ? ",\"partial last bin dropped\"" : "") << "],\n";
    f << " \"wall_time_s\":" << Fmt(wallS, 3) << ",\n";
    f << " \"wall_per_sim_hour_s\":" << Fmt(wallS / std::max(1e-9, cfg.simHours), 3) << "\n";
    f << "}\n";
}

void Engine::Run()
{
    wall0 = std::chrono::steady_clock::now();
    MkDir(cfg.outDir);
    if (cfg.fidelity == "high")
    {
        high = new HighNet(*this);
        high->Build();
    }
    WriteStatic();
    ns3::Simulator::Schedule(ns3::Seconds(0), &Engine::Step, this, 0);
    ns3::Simulator::Stop(ns3::Seconds(static_cast<double>(simS)) + ns3::MilliSeconds(500));
    ns3::Simulator::Run();
    Finish();
    double w = std::chrono::duration<double>(std::chrono::steady_clock::now() - wall0).count();
    WriteManifest(w);
    std::cout << "[MWU] fidelity=" << cfg.fidelity << " devices=" << T.ne.size() << " links=" << T.lk.size()
              << " carriers=" << cd.size() / 2 << " bins=" << nBins << " radio_rows=" << g_rowsRadio
              << " eth_rows=" << g_rowsEth << " events=" << events.size() << " wall_s=" << Fmt(w, 2)
              << " wall_per_sim_hour_s=" << Fmt(w / cfg.simHours, 2);
    if (high)
    {
        std::cout << " pkts_sent=" << high->sent << " pkts_rx=" << high->Received() << " ns3_recomputes=" << high->recomputes;
    }
    std::cout << std::endl;
    if (!cfg.legacy)
    {
        std::cout << "[MWU] realism v1: catalog scopes " << (catScopeLoaded ? "loaded" : "not loaded")
                  << ", scheduled raises skipped (state machine held the alarm) " << schedHeld;
        if (high)
        {
            std::cout << ", tcp closed " << high->tcpClosed << " reconnects " << high->tcpReconnects << " down_drops "
                      << high->tcpDownDrops;
        }
        std::cout << std::endl;
    }
    ns3::Simulator::Destroy();
}

} // namespace mwu

int main(int argc, char** argv)
{
    mwu::Config cfg;
    cfg.binary = argv[0];
    ns3::CommandLine cmd(__FILE__);
    cmd.Usage("Unified microwave-network simulator. Writes the canonical bundle to --outDir.");
    cmd.AddValue("topo", "topology.json ({from,to} or {a,b} links, linked_ids)", cfg.topo);
    cmd.AddValue("calib", "calibration JSON; missing keys use documented fallbacks", cfg.calib);
    cmd.AddValue("faults", "scenario spec ID:target[:k=v;...]@t0[:t1],...", cfg.faults);
    cmd.AddValue("fidelity", "low|high", cfg.fidelity);
    cmd.AddValue("simHours", "simulated hours", cfg.simHours);
    cmd.AddValue("startEpoch", "UTC epoch of t=0 (default 2030-01-06 00:00 UTC)", cfg.startEpoch);
    cmd.AddValue("seed", "master seed (per-entity streams derive from it)", cfg.seed);
    cmd.AddValue("background", "1 = background fades, chronic hops, PM gaps, weekly demand, nuisance alarms", cfg.background);
    cmd.AddValue("outDir", "output directory (canonical bundle)", cfg.outDir);
    cmd.AddValue("emit1s", "1 = write debug_1s/ per-second files", cfg.emit1s);
    cmd.AddValue("emitOrigState", "1 = write orig_state/ for writer/orig_alarms.py (other outputs unchanged)",
                 cfg.emitOrigState);
    cmd.AddValue("rateScale", "high fidelity: packet rates and device rates divided by this", cfg.rateScale);
    cmd.AddValue("pktSize", "high fidelity: UDP payload bytes", cfg.pktSize);
    cmd.AddValue("alarmCatalog", "optional writer/alarm_catalog.json to check alarm keys against", cfg.alarmCatalog);
    cmd.AddValue("legacy", "1 = first model (core flows only, traffic and thresholds v1)", cfg.legacy);
    cmd.AddValue("realismSkip", "comma-separated realism step ids to turn off (default: the compiled-in skip set, empty = all on; none = all on)", cfg.realismSkip);
    cmd.AddValue("vpnShare", "share of a VPN leaf's demand carried by its VPN (0 = no VPN flows)", cfg.vpnShare);
    cmd.AddValue("vpnMinHops", "minimum hop distance between VPN endpoints", cfg.vpnMinHops);
    cmd.AddValue("vpnExtra", "1 = extra random leaf-to-leaf VPNs as in the original simulator, 0 = none", cfg.vpnExtra);
    cmd.AddValue("tcpShare", "high fidelity: share of flows carried over TCP (rest UDP)", cfg.tcpShare);
    cmd.AddValue("realism55ForcedBer", "[TD] 5.5 D7 opt-in: 1 = forced/static scenario errors raise Radio excessive BER",
                 cfg.realism55ForcedBer);
    cmd.AddValue("vpnPolicy", "[TG] 6.11 VPN policy: leaf (farthest leaf, default) or hub (spoke -> aggregation hub)", cfg.vpnPolicy);
    cfg.realismSkip = kRealismDefaultSkip; // [INT] compiled-in default skip set when --realismSkip is not given
    cmd.Parse(argc, argv);
    g_realismLegacy = cfg.legacy != 0; // [REALISM-SWITCH]
    {
        // [INT] "none" = no step skipped (overrides the compiled-in default; ns-3 refuses an empty --realismSkip=)
        std::stringstream ss(cfg.realismSkip == "none" ? std::string() : cfg.realismSkip);
        std::string tok;
        while (std::getline(ss, tok, ','))
            if (!tok.empty())
                g_realismSkip.insert(tok);
    }
    // [INT] an unknown id (a typo) or a step that cannot be switched off (kRealismFixed) stops the run, exit code 2
    for (const std::string& id : g_realismSkip)
    {
        if (!mwu::RealismSwitchable(id))
        {
            const std::vector<std::string> all = mwu::RealismIds(mwu::kRealismSteps);
            const bool known = std::find(all.begin(), all.end(), id) != all.end();
            mwu::Die("--realismSkip: " + id + (known ? " is not switchable (a Phase 0 / Phase 1 step gated by --legacy only)"
                                                     : " is not a realism step of this build"));
        }
    }
    if (cfg.topo.empty())
    {
        mwu::Die("--topo is required");
    }
    if (cfg.fidelity != "low" && cfg.fidelity != "high")
    {
        mwu::Die("--fidelity must be low or high");
    }
    if (cfg.rateScale <= 0)
    {
        mwu::Die("--rateScale must be > 0");
    }
    static mwu::Engine E;
    E.cfg = cfg;
    E.Init();
    E.Run();
    return 0;
}
