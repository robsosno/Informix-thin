// Writes tests/fixtures/values.json from the internal codec of Informix.Data.
//
// The types are internal and visible only to an assembly named Informix.Data.Tests, so work
// on a copy: put the Informix.Data project folder (without bin/obj) next to a folder holding
// this file and Gen.csproj, then run "dotnet run > values.json" in that folder.
using System.Globalization;
using System.Text.Json;
using Informix.Data.Types;
using Informix.Data.Wire;
using Informix.Data;

var inv = CultureInfo.InvariantCulture;
var cases = new List<Dictionary<string, object>>();
string Hex(byte[] b) => Convert.ToHexString(b).ToLowerInvariant();
void Add(string kind, object value, byte[] wire, int qualifier = 0) =>
    cases.Add(new() { ["kind"] = kind, ["value"] = value, ["wire"] = Hex(wire), ["qualifier"] = qualifier });

foreach (short v in new short[] { 0, 1, -1, 32767, -32767, short.MinValue, 1234 })
    Add("smallint", v, IfxWireConverter.ToInt16(v));
foreach (int v in new[] { 0, 1, -1, int.MaxValue, -int.MaxValue, int.MinValue, 123456789 })
    Add("integer", v, IfxWireConverter.ToInt32(v));
foreach (long v in new[] { 0L, 1, -1, long.MaxValue, -long.MaxValue, 4294967296L, 4294967295L, -5000000000L })
{
    Add("int8", v, IfxWireConverter.ToInt8(v));
    Add("bigint", v, IfxWireConverter.ToBigInt(v));
}
foreach (double v in new[] { 0.0, 1.5, -1.5, double.MaxValue, double.Epsilon, Math.PI })
    Add("float", v.ToString("R", inv), IfxWireConverter.ToDouble(v));
foreach (float v in new[] { 0f, 1.5f, -1.5f, 3.25f })
    Add("smallfloat", v.ToString("R", inv), IfxWireConverter.ToReal(v));
foreach (var d in new[] { new DateTime(1, 1, 1), new DateTime(1899, 12, 31), new DateTime(1900, 1, 1),
    new DateTime(1900, 3, 1), new DateTime(2000, 2, 29), new DateTime(2026, 12, 13), new DateTime(9999, 12, 31),
    new DateTime(1582, 10, 15), new DateTime(2100, 3, 1) })
    Add("date", d.ToString("yyyy-MM-dd", inv), IfxWireConverter.ToDate(d));

foreach (var text in new[] { "0", "1", "-1", "0.5", "-0.5", "0.05", "100", "-100", "1234567.891", "-1234567.891",
    "0.000001", "-0.000001", "12345678901234567890.12345678", "99999999999999999999.999999",
    "1.500", "0.00", "10", "101", "1000000", "-99", "3.14159265358979323846", "79228162514264337593543950335",
    "0.0000000000000000000000000001", "123456789012345678901234.5678" })
{
    var m = decimal.Parse(text, inv);
    Add("decimal", text, PackedValue.FromDecimal(m).ToWireBytes(), m.Scale);
}

short Q(IfxTimeUnit s, IfxTimeUnit e) => IfxQualifier.ForDateTime(s, e);
var units = new[] { IfxTimeUnit.Year, IfxTimeUnit.Month, IfxTimeUnit.Day, IfxTimeUnit.Hour, IfxTimeUnit.Minute, IfxTimeUnit.Second };
var moments = new[] { new DateTime(2026, 12, 13, 23, 59, 58).AddTicks(1234500), new DateTime(1, 1, 1),
    new DateTime(9999, 12, 31, 23, 59, 59).AddTicks(9999900), new DateTime(2000, 2, 29, 0, 0, 7) };
foreach (var moment in moments)
{
    foreach (var start in units)
        foreach (var end in new[] { IfxTimeUnit.Month, IfxTimeUnit.Day, IfxTimeUnit.Hour, IfxTimeUnit.Minute,
            IfxTimeUnit.Second, IfxTimeUnit.Fraction1, IfxTimeUnit.Fraction3, IfxTimeUnit.Fraction5 })
        {
            if (end < start) continue;
            short q = Q(start, end);
            Add("datetime", moment.ToString("yyyy-MM-ddTHH:mm:ss.fffff", inv), PackedValue.FromDateTime(moment, q).ToWireBytes(), q);
        }
}

foreach (var (seconds, micros) in new (long, long)[] { (0, 0), (1, 0), (-1, 0), (86400, 0), (90061, 123450),
    (-90061, -123450), (0, 10), (0, -10), (999999999L * 86400 + 86399, 999990), (-(123456L * 86400 + 5), 0), (359999, 0) })
{
    var lead = Math.Max(2, (Math.Abs(seconds) / 86400).ToString().Length);
    var end = micros == 0 ? IfxTimeUnit.Second : IfxTimeUnit.Fraction5;
    short q = IfxQualifier.ForInterval(lead, IfxTimeUnit.Day, end);
    var v = new IfxIntervalDayFraction(seconds, micros * 1000, q);
    var p = PackedValue.FromInterval(v);
    Add("interval_df", new long[] { seconds, micros }, p.ToWireBytes(), p.Qualifier);
}
foreach (long months in new[] { 0L, 1, -1, 11, 12, -14, 1199, 1200, 12345 * 12 + 6, -999999999L * 12 - 11 })
{
    var lead = Math.Max(2, (Math.Abs(months) / 12).ToString().Length);
    short q = IfxQualifier.ForInterval(lead, IfxTimeUnit.Year, IfxTimeUnit.Month);
    var p = PackedValue.FromInterval(new IfxIntervalYearMonth(months, q));
    Add("interval_ym", months, p.ToWireBytes(), p.Qualifier);
}

Console.WriteLine(JsonSerializer.Serialize(cases));
