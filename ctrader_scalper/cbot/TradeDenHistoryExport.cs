// TradeDen History Export - DATA ONLY. Contains no order, position or account-changing code.
//
// Runs once inside the already logged-in cTrader desktop (cTrader Automate API, the supported route),
// downloads M15 and H1 bars from the broker's history server and writes them to CSV, then stops itself.
// Only bars with an open time in [StartDate, EndDate) are written (default 2016-01-01 .. 2022-01-01), so
// later data (spent presample 2022-2024, baselines 2024-2026) never reaches the research folder.
//
// Output: Documents\TradeDenScalper\history\<RUN>\<NAME>_<TF>.csv   (t_utc,open,high,low,close,tick_volume)
//         Documents\TradeDenScalper\history\<RUN>\export_report.json (first/last bar and count per file)
// Refuses to run on a live account (demo only), like the TradeDen Collector.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using cAlgo.API;

namespace cAlgo.Robots
{
    [Robot(TimeZone = TimeZones.UTC, AccessRights = AccessRights.FullAccess)]
    public class TradeDenHistoryExport : Robot
    {
        [Parameter("Start date (UTC, yyyy-MM-dd)", DefaultValue = "2016-01-01")]
        public string StartText { get; set; }

        [Parameter("End date, exclusive (UTC, yyyy-MM-dd)", DefaultValue = "2022-01-01")]
        public string EndText { get; set; }

        // name=alias1|alias2 ; the first alias the broker knows is used
        [Parameter("Symbols", DefaultValue = "NAS100=USTEC|NAS100|US100;US500=US500|SPX500;GER40=DE40|GER40|DE30;EURUSD=EURUSD;GBPUSD=GBPUSD;USDJPY=USDJPY;USDCHF=USDCHF;USDCAD=USDCAD;AUDUSD=AUDUSD;NZDUSD=NZDUSD;EURJPY=EURJPY;GBPJPY=GBPJPY;XAUUSD=XAUUSD;XAGUSD=XAGUSD")]
        public string SymbolList { get; set; }

        [Parameter("Timeframes", DefaultValue = "M15,H1")]
        public string TimeframeList { get; set; }

        private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;

        protected override void OnStart()
        {
            if (Account.IsLive)
            {
                Print("TradeDen History Export refuses to run on a live account. Use the demo account.");
                Stop();
                return;
            }
            DateTime start = DateTime.SpecifyKind(DateTime.ParseExact(StartText.Trim(), "yyyy-MM-dd", Inv), DateTimeKind.Utc);
            DateTime end = DateTime.SpecifyKind(DateTime.ParseExact(EndText.Trim(), "yyyy-MM-dd", Inv), DateTimeKind.Utc);
            string run = DateTime.UtcNow.ToString("yyyyMMdd'T'HHmmss'Z'", Inv);
            string folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "TradeDenScalper", "history", run);
            Directory.CreateDirectory(folder);

            var report = new StringBuilder();
            report.Append("{\"generated_utc\":\"").Append(DateTime.UtcNow.ToString("o", Inv)).Append("\",")
                  .Append("\"broker\":\"").Append(Esc(Account.BrokerName)).Append("\",\"is_live\":false,")
                  .Append("\"start\":\"").Append(StartText).Append("\",\"end_exclusive\":\"").Append(EndText).Append("\",\"files\":[");
            bool firstEntry = true;

            foreach (string item in SymbolList.Split(new[] { ';' }, StringSplitOptions.RemoveEmptyEntries))
            {
                string[] kv = item.Split('=');
                string name = kv[0].Trim();
                string broker = null;
                foreach (string a in (kv.Length > 1 ? kv[1] : name).Split('|'))
                {
                    string cand = a.Trim();
                    if (cand.Length > 0 && Symbols.Exists(cand)) { broker = cand; break; }
                }
                foreach (string tfName in TimeframeList.Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    string tfn = tfName.Trim().ToUpperInvariant();
                    if (!firstEntry) report.Append(',');
                    firstEntry = false;
                    report.Append("{\"name\":\"").Append(name).Append("\",\"tf\":\"").Append(tfn).Append("\",");
                    if (broker == null)
                    {
                        report.Append("\"error\":\"symbol not offered by broker\"}");
                        Print(name + ": not offered by broker");
                        continue;
                    }
                    TimeFrame tf = tfn == "H1" ? TimeFrame.Hour : tfn == "M15" ? TimeFrame.Minute15 : null;
                    if (tf == null) { report.Append("\"error\":\"unsupported timeframe\"}"); continue; }
                    try
                    {
                        Bars bars = MarketData.GetBars(tf, broker);
                        int guard = 0;
                        while (bars.Count > 0 && bars.OpenTimes[0] > start && guard++ < 5000)
                        {
                            if (bars.LoadMoreHistory() <= 0) break;
                        }
                        string path = Path.Combine(folder, name + "_" + tfn + ".csv");
                        int written = 0;
                        DateTime first = DateTime.MinValue, last = DateTime.MinValue;
                        using (var w = new StreamWriter(path, false, new UTF8Encoding(false)))
                        {
                            w.WriteLine("t_utc,open,high,low,close,tick_volume");
                            for (int i = 0; i < bars.Count; i++)
                            {
                                DateTime t = bars.OpenTimes[i];
                                if (t < start || t >= end) continue;
                                if (written == 0) first = t;
                                last = t;
                                written++;
                                w.WriteLine(t.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", Inv) + "," + D(bars.OpenPrices[i]) + "," + D(bars.HighPrices[i]) + ","
                                            + D(bars.LowPrices[i]) + "," + D(bars.ClosePrices[i]) + "," + D(bars.TickVolumes[i]));
                            }
                        }
                        DateTime earliest = bars.Count > 0 ? bars.OpenTimes[0] : DateTime.MinValue;
                        report.Append("\"broker_symbol\":\"").Append(broker).Append("\",\"bars\":").Append(written)
                              .Append(",\"first\":\"").Append(written > 0 ? first.ToString("o", Inv) : "").Append("\"")
                              .Append(",\"last\":\"").Append(written > 0 ? last.ToString("o", Inv) : "").Append("\"")
                              .Append(",\"server_earliest\":\"").Append(earliest.ToString("o", Inv)).Append("\"}");
                        Print(name + " " + tfn + ": " + written + " bars written, server history starts " + earliest.ToString("yyyy-MM-dd", Inv));
                    }
                    catch (Exception ex)
                    {
                        report.Append("\"error\":\"").Append(Esc(ex.Message)).Append("\"}");
                        Print(name + " " + tfn + " failed: " + ex.Message);
                    }
                }
            }
            report.Append("]}");
            System.IO.File.WriteAllText(Path.Combine(folder, "export_report.json"), report.ToString(), new UTF8Encoding(false));
            Print("TradeDen History Export finished (data only, no orders). Output: " + folder);
            Stop();
        }

        private static string D(double v) { return v.ToString("R", Inv); }

        private static string Esc(string s) { return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\""); }
    }
}
