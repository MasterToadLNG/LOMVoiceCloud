using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Runtime.CompilerServices;
using BepInEx;
#if BEPINEX6
using BepInEx.Unity.Mono;
#endif
using HarmonyLib;
using UnityEngine;

namespace LomVoice
{
    [BepInPlugin("com.lom.voicespy", "LOM Voice Spy", "0.1.8")]
    public class VoiceSpy : BaseUnityPlugin
    {
        const string PluginVersion = "0.1.8";
        static readonly object _lock = new object();
        static readonly Queue<string> _queue = new Queue<string>();
        static readonly AutoResetEvent _signal = new AutoResetEvent(false);
        static Thread _writer;
        static StreamWriter _sw;
        static string _path;
        static readonly Queue<string> _lookQueue = new Queue<string>();
        static int _debugCount = 0;
        static StreamWriter _lookSw;
        static string _lookPath;
        static string _dataDir;
        static string _startedAt;
        static readonly Dictionary<string, string> _hookResults = new Dictionary<string, string>();
        static readonly object _runtimeLock = new object();
        static int _lomAssistantSeen = 0;
        static int _speechAdapterHits = 0;
        static string _branchPath;
        static StreamWriter _branchSw;
        static readonly object _branchLogLock = new object();
        static readonly object _choiceMapLock = new object();
        static readonly Dictionary<string, string> _storyTextKeys =
            new Dictionary<string, string>();
        static readonly Dictionary<object, OptionIdentity> _optionByClosure =
            new Dictionary<object, OptionIdentity>(
                new ReferenceComparer());
        static readonly List<string> _diceKeys = new List<string>();
        static string _diceHeader = "";
        static long _diceKeysAt = 0;
        static int _branchEventCount = 0;
        static int _branchAttemptCount = 0;
        static int _branchLogErrors = 0;
        static int _branchCaptureErrors = 0;
        static int _choiceHookCalls = 0;
        static string _branchLastEvent = "";
        static string _branchLastError = "";
        static string _choiceHookLast = "";
        static long _branchLastAttemptAt = 0;
        static long _choiceHookLastAt = 0;
        static string _lastText = null;
        static DateTime _lastAt = DateTime.MinValue;
        static FieldInfo _nameTextField;
        static PropertyInfo _speakingProp;
        static PropertyInfo _charNameProp;
        static bool _debugEnabled;
        static string _autoAdvancePath;
        static string _lastAutoAdvanceRaw = "";
        static float _nextAutoAdvancePoll = 0f;
        static readonly object _autoAdvanceLock = new object();
        static long _lastDialogueAt = 0;
        static int _autoAdvanceHandled = 0;
        static int _autoAdvanceIgnored = 0;
        static string _autoAdvanceLastReason = "idle";
        static long _autoAdvanceLastAt = 0;

        sealed class OptionIdentity
        {
            public string Key;
            public string Text;
        }

        sealed class ReferenceComparer : IEqualityComparer<object>
        {
            public new bool Equals(object left, object right)
            {
                return object.ReferenceEquals(left, right);
            }

            public int GetHashCode(object value)
            {
                return RuntimeHelpers.GetHashCode(value);
            }
        }

        static string ResolveDataDir()
        {
            string dir = Environment.GetEnvironmentVariable("LOMVOICE_DIR");
            if (!string.IsNullOrEmpty(dir)) return dir;
            try
            {
                string assemblyDir = Path.GetDirectoryName(
                    Assembly.GetExecutingAssembly().Location);
                string pathFile = Path.Combine(
                    assemblyDir, "LomVoiceSpy.path.txt");
                if (File.Exists(pathFile))
                {
                    string configured = File.ReadAllText(pathFile).Trim();
                    if (!string.IsNullOrEmpty(configured)) return configured;
                }
            }
            catch
            {
            }
            string product = Environment.GetEnvironmentVariable("LOMVOICE_PRODUCT");
            string legacy = Environment.GetEnvironmentVariable(
                "LOMVOICE_LEGACY_DIR");
            if (product != "1" && !string.IsNullOrEmpty(legacy)
                    && Directory.Exists(legacy)) return legacy;
            return Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "HuoxiaPeiyin", "data");
        }

        void Awake()
        {
            try
            {
                _instance = this;
                _debugEnabled = Environment.GetEnvironmentVariable("LOMVOICE_DEBUG") == "1";
                string dir = ResolveDataDir();
                try { Directory.CreateDirectory(dir); }
                catch
                {
                    dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "LOMVoice");
                    Directory.CreateDirectory(dir);
                }
                _path = Path.Combine(dir, "lines.jsonl");
                _sw = new StreamWriter(new FileStream(_path, FileMode.Append, FileAccess.Write, FileShare.ReadWrite), new UTF8Encoding(false));
                _sw.AutoFlush = true;
                _planPath = Path.Combine(dir, "battle_plan.jsonl");
                _planSw = new StreamWriter(new FileStream(_planPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite), new UTF8Encoding(false));
                _planSw.AutoFlush = true;
                try
                {
                    _branchPath = Path.Combine(dir, "branch_events.jsonl");
                    _branchSw = new StreamWriter(
                        new FileStream(_branchPath, FileMode.Append,
                            FileAccess.Write, FileShare.ReadWrite),
                        new UTF8Encoding(false));
                    _branchSw.AutoFlush = true;
                }
                catch
                {
                    _branchSw = null;
                }
                _dataDir = dir;
                _autoAdvancePath = Path.Combine(dir, "auto_advance.json");
                _startedAt = DateTime.UtcNow.ToString("o");
                if (_debugEnabled)
                {
                    _lookPath = Path.Combine(dir, "lookahead.jsonl");
                    _lookSw = new StreamWriter(new FileStream(_lookPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite), new UTF8Encoding(false));
                    _lookSw.AutoFlush = true;
                }
                _writer = new Thread(Loop);
                _writer.IsBackground = true;
                _writer.Start();
                Logger.LogInfo("[LomVoice] ready -> " + _path);
                Patch();
                WriteRuntimeStatus(dir);
                Invoke("RefreshRuntimeStatus", 2f);
            }
            catch (Exception e)
            {
                Logger.LogError("[LomVoice] init failed: " + e);
            }
        }

        void RefreshRuntimeStatus()
        {
            try { WriteRuntimeStatus(_dataDir); }
            catch { }
        }

        void Update()
        {
            try { PollAutoAdvance(); }
            catch { }
        }

        void OnDestroy()
        {
            try
            {
                _signal.Set();
                if (_writer != null) _writer.Join(500);
                if (_sw != null) _sw.Flush();
                if (_planSw != null) _planSw.Flush();
                lock (_branchLogLock)
                {
                    if (_branchSw != null)
                    {
                        _branchSw.Flush();
                        _branchSw.Dispose();
                        _branchSw = null;
                    }
                }
            }
            catch { }
        }

        static void Loop()
        {
            while (true)
            {
                _signal.WaitOne(200);
                string[] batch = null;
                lock (_lock)
                {
                    if (_queue.Count > 0)
                    {
                        batch = _queue.ToArray();
                        _queue.Clear();
                    }
                }
                string[] lookBatch = null;
                lock (_lookQueue)
                {
                    if (_lookQueue.Count > 0)
                    {
                        lookBatch = _lookQueue.ToArray();
                        _lookQueue.Clear();
                    }
                }
                if (lookBatch != null && _lookSw != null)
                {
                    try
                    {
                        for (int i = 0; i < lookBatch.Length; i++) _lookSw.WriteLine(lookBatch[i]);
                        _lookSw.Flush();
                    }
                    catch { }
                }
                if (batch != null)
                {
                    try
                    {
                        for (int i = 0; i < batch.Length; i++) _sw.WriteLine(batch[i]);
                        _sw.Flush();
                    }
                    catch { }
                }
            }
        }

        static readonly string[] TriggerHintLabels = new string[] {
            "可触发：", "可觸發：", "Can trigger:", "発生可能：", "발생 가능:"
        };

        static bool DetectLomAssistant()
        {
            if (_lomAssistantSeen == 1) return true;
            try
            {
                Assembly[] assemblies = AppDomain.CurrentDomain.GetAssemblies();
                for (int i = 0; i < assemblies.Length; i++)
                {
                    Assembly asm = assemblies[i];
                    string name = asm.GetName().Name ?? "";
                    if (name.Equals("LOMAssistant", StringComparison.OrdinalIgnoreCase)
                            || name.StartsWith("LOMAssistant.", StringComparison.OrdinalIgnoreCase)
                            || asm.GetType("LOMAssistant.LOMAssistantPlugin", false) != null)
                    {
                        _lomAssistantSeen = 1;
                        return true;
                    }
                }
            }
            catch
            {
            }
            return false;
        }

        static bool IsTriggerHintSuffix(string suffix)
        {
            if (string.IsNullOrEmpty(suffix) || suffix.Length < 3) return false;
            char open = suffix[0];
            char close = suffix[suffix.Length - 1];
            if (!((open == '(' && (close == ')' || close == '）'))
                    || (open == '（' && (close == ')' || close == '）'))))
                return false;
            string inner = suffix.Substring(1, suffix.Length - 2).TrimStart();
            while (inner.StartsWith("<", StringComparison.Ordinal))
            {
                int end = inner.IndexOf('>');
                if (end <= 0) break;
                inner = inner.Substring(end + 1).TrimStart();
            }
            for (int i = 0; i < TriggerHintLabels.Length; i++)
            {
                if (inner.StartsWith(
                        TriggerHintLabels[i],
                        StringComparison.OrdinalIgnoreCase))
                    return true;
            }
            return false;
        }

        static string RemoveTrailingLomAssistantHint(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return raw;
            string value = raw.TrimEnd();
            int ascii = value.LastIndexOf('(');
            int wide = value.LastIndexOf('（');
            int start = Math.Max(ascii, wide);
            while (start > 0)
            {
                string suffix = value.Substring(start);
                if (IsTriggerHintSuffix(suffix))
                {
                    string cleaned = value.Substring(0, start).TrimEnd();
                    if (cleaned.Length > 0) return cleaned;
                }
                ascii = value.LastIndexOf('(', start - 1);
                wide = value.LastIndexOf('（', start - 1);
                start = Math.Max(ascii, wide);
            }
            return raw;
        }

        static string SpeechCaptureText(string raw)
        {
            if (string.IsNullOrEmpty(raw) || !DetectLomAssistant()) return raw;
            string cleaned = RemoveTrailingLomAssistantHint(raw);
            if (!string.Equals(cleaned, raw, StringComparison.Ordinal))
            {
                int hits = Interlocked.Increment(ref _speechAdapterHits);
                if (hits == 1)
                {
                    try { WriteRuntimeStatus(_dataDir); }
                    catch { }
                }
            }
            return cleaned;
        }

        static void RecordHook(string target, string status)
        {
            lock (_hookResults)
            {
                _hookResults[target] = status;
            }
        }

        static bool VerifyHook(Harmony h, MethodBase target)
        {
            try
            {
                Patches info = Harmony.GetPatchInfo(target);
                if (info == null || info.Owners == null) return false;
                foreach (string owner in info.Owners)
                {
                    if (owner == h.Id) return true;
                }
            }
            catch
            {
            }
            return false;
        }

        static void WriteRuntimeStatus(string dir)
        {
            if (string.IsNullOrEmpty(dir)) return;
            int ok = 0;
            StringBuilder sb = new StringBuilder(640);
            sb.Append("{\"version\":\"").Append(PluginVersion);
            sb.Append("\",\"pid\":")
                .Append(System.Diagnostics.Process.GetCurrentProcess().Id);
            sb.Append(",\"started_at\":\"").Append(Escape(_startedAt));
            sb.Append("\",\"data_dir\":\"").Append(Escape(dir));
            sb.Append("\",\"hooks\":{");
            lock (_hookResults)
            {
                bool first = true;
                foreach (KeyValuePair<string, string> pair in _hookResults)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    sb.Append('"').Append(Escape(pair.Key)).Append("\":\"")
                        .Append(Escape(pair.Value)).Append('"');
                    if (pair.Value == "patched") ok++;
                }
            }
            sb.Append("},\"hook_ok\":").Append(ok);
            sb.Append(",\"hook_total\":").Append(_hookResults.Count);
            sb.Append(",\"lomassistant_detected\":")
                .Append(DetectLomAssistant() ? "true" : "false");
            sb.Append(",\"text_adapters\":[\"lomassistant_trigger_hint_v1\"]");
            sb.Append(",\"speech_adapter_hits\":").Append(_speechAdapterHits);
            sb.Append(",\"choice_recording\":\"");
            sb.Append(!string.IsNullOrEmpty(_branchPath)
                ? "record_only" : "unavailable");
            sb.Append("\"");
            sb.Append(",\"branch_events_file\":\"branch_events.jsonl\"");
            sb.Append(",\"branch_events_captured\":")
                .Append(_branchEventCount);
            sb.Append(",\"branch_events_attempted\":")
                .Append(_branchAttemptCount);
            sb.Append(",\"branch_log_errors\":")
                .Append(_branchLogErrors);
            sb.Append(",\"branch_capture_errors\":")
                .Append(_branchCaptureErrors);
            sb.Append(",\"branch_last_event\":\"")
                .Append(Escape(_branchLastEvent)).Append("\"");
            sb.Append(",\"branch_last_attempt_at\":")
                .Append(_branchLastAttemptAt);
            sb.Append(",\"branch_last_error\":\"")
                .Append(Escape(_branchLastError)).Append("\"");
            sb.Append(",\"choice_hook_calls\":")
                .Append(_choiceHookCalls);
            sb.Append(",\"choice_hook_last\":\"")
                .Append(Escape(_choiceHookLast)).Append("\"");
            sb.Append(",\"choice_hook_last_at\":")
                .Append(_choiceHookLastAt);
            sb.Append(",\"auto_advance_handled\":")
                .Append(_autoAdvanceHandled);
            sb.Append(",\"auto_advance_ignored\":")
                .Append(_autoAdvanceIgnored);
            sb.Append(",\"auto_advance_last_reason\":\"")
                .Append(Escape(_autoAdvanceLastReason)).Append("\"");
            sb.Append(",\"auto_advance_last_at\":")
                .Append(_autoAdvanceLastAt);
            sb.Append('}');
            string runtimePath = Path.Combine(dir, "plugin_runtime.json");
            lock (_runtimeLock)
            {
                File.WriteAllText(
                    runtimePath, sb.ToString(), new UTF8Encoding(false));
            }
        }

        static bool TryParseAutoAdvanceRequest(
                string raw, out long dialogAt, out long createdAt)
        {
            dialogAt = JsonLongField(raw, "dialog_at");
            createdAt = JsonLongField(raw, "created_at");
            return dialogAt > 0 && createdAt > 0;
        }

        static long JsonLongField(string raw, string name)
        {
            if (string.IsNullOrEmpty(raw) || string.IsNullOrEmpty(name))
                return 0;
            string marker = "\"" + name + "\":";
            int at = raw.IndexOf(marker, StringComparison.Ordinal);
            if (at < 0) return 0;
            int i = at + marker.Length;
            while (i < raw.Length && char.IsWhiteSpace(raw[i])) i++;
            bool negative = false;
            if (i < raw.Length && raw[i] == '-')
            {
                negative = true;
                i++;
            }
            long value = 0;
            bool any = false;
            while (i < raw.Length && raw[i] >= '0' && raw[i] <= '9')
            {
                any = true;
                value = value * 10 + (raw[i] - '0');
                i++;
            }
            if (!any) return 0;
            return negative ? -value : value;
        }

        static void NoteAutoAdvance(bool handled, string reason)
        {
            if (handled) Interlocked.Increment(ref _autoAdvanceHandled);
            else Interlocked.Increment(ref _autoAdvanceIgnored);
            lock (_autoAdvanceLock)
            {
                _autoAdvanceLastReason = reason ?? "";
                _autoAdvanceLastAt = UnixMilliseconds();
            }
            try { WriteRuntimeStatus(_dataDir); }
            catch { }
        }

        static void PollAutoAdvance()
        {
            if (string.IsNullOrEmpty(_autoAdvancePath))
                return;
            float tick = Time.unscaledTime;
            if (tick < _nextAutoAdvancePoll) return;
            _nextAutoAdvancePoll = tick + 0.1f;
            if (!File.Exists(_autoAdvancePath)) return;

            string raw;
            try
            {
                raw = File.ReadAllText(
                    _autoAdvancePath, new UTF8Encoding(false)).Trim();
            }
            catch
            {
                return;
            }
            if (string.IsNullOrEmpty(raw)
                    || string.Equals(
                        raw, _lastAutoAdvanceRaw, StringComparison.Ordinal))
                return;

            long dialogAt;
            long createdAt;
            if (!TryParseAutoAdvanceRequest(
                    raw, out dialogAt, out createdAt))
            {
                _lastAutoAdvanceRaw = raw;
                NoteAutoAdvance(false, "invalid_request");
                return;
            }
            long now = UnixMilliseconds();
            if (createdAt > now + 5000 || now - createdAt > 10000)
            {
                _lastAutoAdvanceRaw = raw;
                NoteAutoAdvance(false, "stale_request");
                return;
            }
            lock (_autoAdvanceLock)
            {
                if (_lastDialogueAt <= 0 || dialogAt != _lastDialogueAt)
                {
                    _lastAutoAdvanceRaw = raw;
                    NoteAutoAdvance(false, "dialogue_mismatch");
                    return;
                }
            }

            string reason;
            int result = TryAdvanceLinearStory(out reason);
            if (result == 2) return;
            _lastAutoAdvanceRaw = raw;
            NoteAutoAdvance(
                result == 1,
                result == 1 ? "advanced" : reason);
        }

        static object GetStaticMember(Type type, string name)
        {
            if (type == null) return null;
            try
            {
                PropertyInfo property = type.GetProperty(
                    name, BindingFlags.Public | BindingFlags.NonPublic
                        | BindingFlags.Static);
                if (property != null)
                    return property.GetValue(null, null);
                FieldInfo field = type.GetField(
                    name, BindingFlags.Public | BindingFlags.NonPublic
                        | BindingFlags.Static);
                return field == null ? null : field.GetValue(null);
            }
            catch
            {
                return null;
            }
        }

        static object GetMember(Type type, object instance, string name)
        {
            if (type == null || instance == null) return null;
            try
            {
                PropertyInfo property = type.GetProperty(
                    name, BindingFlags.Public | BindingFlags.NonPublic
                        | BindingFlags.Instance);
                if (property != null)
                    return property.GetValue(instance, null);
                FieldInfo field = type.GetField(
                    name, BindingFlags.Public | BindingFlags.NonPublic
                        | BindingFlags.Instance);
                return field == null ? null : field.GetValue(instance);
            }
            catch
            {
                return null;
            }
        }

        static bool GetBoolMember(Type type, object instance, string name)
        {
            object value = GetMember(type, instance, name);
            return value is bool && (bool)value;
        }

        static bool ChoiceMenuVisible()
        {
            try
            {
                Type menuType = AccessTools.TypeByName("Fungus.MenuDialog");
                if (menuType == null) return false;
                FieldInfo buttonsField = menuType.GetField(
                    "cachedButtons", BindingFlags.Public
                        | BindingFlags.NonPublic | BindingFlags.Instance);
                UnityEngine.Object[] menus =
                    UnityEngine.Object.FindObjectsOfType(menuType);
                for (int i = 0; i < menus.Length; i++)
                {
                    Behaviour behaviour = menus[i] as Behaviour;
                    if (behaviour == null || !behaviour.isActiveAndEnabled)
                        continue;
                    if (buttonsField == null) return true;
                    Array buttons = buttonsField.GetValue(menus[i]) as Array;
                    if (buttons == null) continue;
                    foreach (object item in buttons)
                    {
                        UnityEngine.UI.Button button =
                            item as UnityEngine.UI.Button;
                        if (button != null && button.isActiveAndEnabled)
                            return true;
                    }
                }
            }
            catch { }
            return false;
        }

        static bool DiceMenuVisible()
        {
            try
            {
                Type diceType = AccessTools.TypeByName(
                    "Mortal.Story.DiceMenuDialog");
                if (diceType == null) return false;
                UnityEngine.Object[] menus =
                    UnityEngine.Object.FindObjectsOfType(diceType);
                for (int i = 0; i < menus.Length; i++)
                {
                    Behaviour behaviour = menus[i] as Behaviour;
                    if (behaviour != null && behaviour.isActiveAndEnabled)
                        return true;
                }
            }
            catch { }
            return false;
        }

        static int TryAdvanceLinearStory(out string reason)
        {
            reason = "";
            try
            {
                string scene = UnityEngine.SceneManagement.SceneManager
                    .GetActiveScene().name;
                if (!string.Equals(scene, "Story", StringComparison.Ordinal))
                {
                    reason = "scene:" + scene;
                    return 0;
                }
                Type storyType = AccessTools.TypeByName(
                    "Mortal.Story.StoryManager");
                object story = GetStaticMember(storyType, "Instance");
                if (storyType == null || story == null)
                {
                    reason = "story_manager_missing";
                    return 0;
                }
                if (!GetBoolMember(storyType, story, "EnableAction"))
                {
                    reason = "story_action_disabled";
                    return 0;
                }
                string[] blockedFields = new string[] {
                    "_panelOpen", "_logOpen", "_menuOpen",
                    "_statusOpen", "_skipDialog", "_autoDialog"
                };
                for (int i = 0; i < blockedFields.Length; i++)
                {
                    if (GetBoolMember(
                            storyType, story, blockedFields[i]))
                    {
                        reason = "blocked" + blockedFields[i];
                        return 0;
                    }
                }
                if (ChoiceMenuVisible())
                {
                    reason = "choice_menu";
                    return 0;
                }
                if (DiceMenuVisible())
                {
                    reason = "dice_menu";
                    return 0;
                }

                Type sayType = AccessTools.TypeByName("Fungus.SayDialog");
                Type writerType = AccessTools.TypeByName("Fungus.Writer");
                Type inputType = AccessTools.TypeByName(
                    "Fungus.DialogInput");
                if (sayType == null || writerType == null
                        || inputType == null)
                {
                    reason = "dialogue_type_missing";
                    return 0;
                }
                MethodInfo getSay = sayType.GetMethod(
                    "GetSayDialog", BindingFlags.Public
                        | BindingFlags.Static);
                object say = getSay == null
                    ? null : getSay.Invoke(null, null);
                UnityEngine.Component component =
                    say as UnityEngine.Component;
                if (component == null)
                {
                    reason = "say_dialog_missing";
                    return 0;
                }
                object writer = component.GetComponent(writerType);
                PropertyInfo waiting = writerType.GetProperty(
                    "IsWaitingForInput", BindingFlags.Public
                        | BindingFlags.NonPublic | BindingFlags.Instance);
                if (writer == null || waiting == null)
                {
                    reason = "writer_missing";
                    return 0;
                }
                object waitingValue = waiting.GetValue(writer, null);
                if (!(waitingValue is bool) || !(bool)waitingValue)
                {
                    reason = "writer_busy";
                    return 2;
                }
                object input = component.GetComponent(inputType);
                MethodInfo nextLine = inputType.GetMethod(
                    "SetNextLineFlag", BindingFlags.Public
                        | BindingFlags.NonPublic | BindingFlags.Instance);
                if (input == null || nextLine == null)
                {
                    reason = "next_line_missing";
                    return 0;
                }
                nextLine.Invoke(input, null);
                reason = "advanced";
                return 1;
            }
            catch (Exception error)
            {
                reason = "exception:" + ExceptionSummary(error);
                return 0;
            }
        }

        static string JsonStringList(List<string> values)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append('[');
            for (int i = 0; i < values.Count; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append('"').Append(Escape(values[i])).Append('"');
            }
            sb.Append(']');
            return sb.ToString();
        }

        static long UnixMilliseconds()
        {
            return UnixMilliseconds(DateTime.UtcNow);
        }

        static long UnixMilliseconds(DateTime value)
        {
            return (long)(value.ToUniversalTime() -
                new DateTime(1970, 1, 1, 0, 0, 0,
                    DateTimeKind.Utc)).TotalMilliseconds;
        }

        static void NoteChoiceHook(string name)
        {
            Interlocked.Increment(ref _choiceHookCalls);
            lock (_branchLogLock)
            {
                _choiceHookLast = name ?? "";
                _choiceHookLastAt = UnixMilliseconds();
            }
        }

        static void RecordBranchCaptureError(
                string stage, Exception error)
        {
            Interlocked.Increment(ref _branchCaptureErrors);
            lock (_branchLogLock)
            {
                _branchLastError = stage + ": " + ExceptionSummary(error);
            }
            try { WriteRuntimeStatus(_dataDir); }
            catch { }
        }

        static void RecordBranchLogError(string message)
        {
            Interlocked.Increment(ref _branchLogErrors);
            lock (_branchLogLock)
            {
                _branchLastError = message ?? "";
            }
        }

        static void LogBranchEvent(string kind, string detailsJson)
        {
            StringBuilder sb = new StringBuilder(256);
            long now = UnixMilliseconds();
            sb.Append("{\"t\":").Append(now);
            sb.Append(",\"kind\":\"").Append(Escape(kind)).Append('"');
            string scene = "";
            try
            {
                scene = UnityEngine.SceneManagement.SceneManager
                    .GetActiveScene().name;
            }
            catch { }
            sb.Append(",\"scene\":\"").Append(Escape(scene)).Append('"');
            if (!string.IsNullOrEmpty(detailsJson))
                sb.Append(',').Append(detailsJson);
            sb.Append('}');
            Interlocked.Increment(ref _branchAttemptCount);
            lock (_branchLogLock)
            {
                _branchLastEvent = kind ?? "";
                _branchLastAttemptAt = now;
            }
            bool written = false;
            lock (_branchLogLock)
            {
                if (_branchSw != null)
                {
                    try
                    {
                        _branchSw.WriteLine(sb.ToString());
                        _branchSw.Flush();
                        written = true;
                    }
                    catch (Exception error)
                    {
                        RecordBranchLogError(
                            "writer: " + ExceptionSummary(error));
                    }
                }
            }
            if (!written && !string.IsNullOrEmpty(_branchPath))
            {
                try
                {
                    File.AppendAllText(
                        _branchPath, sb.ToString() + "\n",
                        new UTF8Encoding(false));
                    written = true;
                }
                catch (Exception error)
                {
                    RecordBranchLogError(
                        "append: " + ExceptionSummary(error));
                }
            }
            if (written)
            {
                Interlocked.Increment(ref _branchEventCount);
                try { WriteRuntimeStatus(_dataDir); }
                catch { }
            }
        }

        static MethodInfo FindMethodByShape(
                string typeName, string methodName, int parameterCount,
                string lastParameterTypeName)
        {
            try
            {
                Type type = AccessTools.TypeByName(typeName);
                if (type == null) return null;
                for (Type current = type;
                        current != null;
                        current = current.BaseType)
                {
                    MethodInfo[] methods = current.GetMethods(
                        BindingFlags.Public | BindingFlags.NonPublic |
                        BindingFlags.Instance | BindingFlags.Static |
                        BindingFlags.DeclaredOnly);
                    for (int i = 0; i < methods.Length; i++)
                    {
                        MethodInfo method = methods[i];
                        if (!string.Equals(method.Name, methodName,
                                StringComparison.Ordinal)) continue;
                        ParameterInfo[] parameters =
                            method.GetParameters();
                        if (parameters.Length != parameterCount) continue;
                        if (!string.IsNullOrEmpty(lastParameterTypeName))
                        {
                            Type lastType =
                                parameters[parameters.Length - 1]
                                    .ParameterType;
                            string last = lastType.Name ?? "";
                            if (last.IndexOf(lastParameterTypeName,
                                    StringComparison.OrdinalIgnoreCase) < 0)
                                continue;
                        }
                        return method;
                    }
                    if (current == current.BaseType)
                        break;
                }
            }
            catch { }
            return null;
        }

        static void InvokePostfixPatch(
                Harmony h, MethodInfo target, HarmonyMethod postfix)
        {
            MethodInfo[] all = typeof(Harmony).GetMethods(
                BindingFlags.Public | BindingFlags.Instance);
            MethodInfo best = null;
            for (int i = 0; i < all.Length; i++)
            {
                MethodInfo method = all[i];
                if (method.Name != "Patch") continue;
                ParameterInfo[] ps = method.GetParameters();
                if (ps.Length < 4) continue;
                if (ps[0].ParameterType != typeof(MethodBase)) continue;
                if (ps[1].ParameterType != typeof(HarmonyMethod)) continue;
                if (ps[2].ParameterType != typeof(HarmonyMethod)) continue;
                if (best == null ||
                        ps.Length > best.GetParameters().Length)
                    best = method;
            }
            if (best == null)
                throw new Exception("no usable Harmony.Patch postfix overload");
            ParameterInfo[] bp = best.GetParameters();
            object[] args = new object[bp.Length];
            args[0] = target;
            args[2] = postfix;
            best.Invoke(h, args);
        }

        static int PatchCaptureMethod(
                Harmony h, string typeName, string methodName,
                int parameterCount, string lastTypeName,
                string callbackName, bool postfix, int priority)
        {
            string label = "choice:" + typeName + "." + methodName;
            try
            {
                MethodInfo target = FindMethodByShape(
                    typeName, methodName, parameterCount, lastTypeName);
                if (target == null)
                {
                    RecordHook(label, "method_not_found");
                    return 0;
                }
                MethodInfo callback = typeof(VoiceSpy).GetMethod(
                    callbackName, BindingFlags.Static |
                    BindingFlags.NonPublic);
                if (callback == null)
                {
                    RecordHook(label, "callback_not_found");
                    return 0;
                }
                HarmonyMethod patch = new HarmonyMethod(callback);
                patch.priority = priority;
                if (postfix)
                    InvokePostfixPatch(h, target, patch);
                else
                    InvokePatch(h, target, patch);
                bool ok = VerifyHook(h, target);
                RecordHook(label, ok ? "patched" : "patch_not_verified");
                return ok ? 1 : 0;
            }
            catch (Exception e)
            {
                RecordHook(label, "failed:" + ExceptionSummary(e));
                return 0;
            }
        }

        static string ExceptionSummary(Exception error)
        {
            StringBuilder sb = new StringBuilder();
            Exception current = error;
            while (current != null)
            {
                if (sb.Length > 0) sb.Append(" -> ");
                sb.Append(current.Message);
                current = current.InnerException;
            }
            return sb.ToString();
        }

        static int PatchChoiceCapture(Harmony h)
        {
            int n = 0;
            n += PatchCaptureMethod(
                h, "Mortal.Core.LeanLocalizationResolver",
                "GetStoryText", 1, "", "CaptureStoryText", true, 1000);
            int menu = PatchCaptureMethod(
                h, "Fungus.MenuDialog", "AddOption",
                4, "Closure", "CaptureMenuAddOption", true, 0);
            if (menu == 0)
            {
                menu = PatchCaptureMethod(
                    h, "Mortal.Core.CustomMenuDialog", "AddOption",
                    4, "Closure", "CaptureMenuAddOption", true, 0);
            }
            n += menu;
            n += PatchCaptureMethod(
                h, "Fungus.MenuDialog", "CallLuaClosure",
                2, "", "CaptureMenuClosure", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "ExecuteRoll",
                3, "", "CaptureDiceExecuteRoll", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "Setup",
                4, "", "CaptureDiceSetup", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "Roll",
                1, "", "CaptureDiceRoll", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "CheckRevolution",
                0, "", "CaptureDiceCheck", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "PressStartButton",
                0, "", "CaptureDiceStart", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "PressRestartButton",
                0, "", "CaptureDiceRestart", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "PressContinueButton",
                0, "", "CaptureDiceConfirm", true, 0);
            n += PatchCaptureMethod(
                h, "Mortal.Story.DiceMenuDialog", "UseFatePoint",
                0, "", "CaptureDiceFate", true, 0);
            return n;
        }

        static void CaptureStoryText(string key, string __result)
        {
            NoteChoiceHook("story_text");
            try
            {
                if (string.IsNullOrEmpty(key) ||
                        !key.StartsWith("O_",
                            StringComparison.OrdinalIgnoreCase) ||
                        string.IsNullOrEmpty(__result))
                    return;
                string text = __result.Trim();
                if (text.Length == 0) return;
                lock (_choiceMapLock)
                {
                    if (_storyTextKeys.Count > 4000)
                        _storyTextKeys.Clear();
                    _storyTextKeys[text] = key;
                }
            }
            catch (Exception error)
            {
                RecordBranchCaptureError("story_text", error);
            }
        }

        static void CaptureMenuAddOption(string __0, object __3)
        {
            NoteChoiceHook("menu_option");
            try
            {
                if (__3 == null || string.IsNullOrEmpty(__0)) return;
                string text = __0.Trim();
                if (text.Length == 0) return;
                string key = "";
                string code = NormalizeOptionEntry(text);
                lock (_choiceMapLock)
                {
                    _storyTextKeys.TryGetValue(text, out key);
                    if (string.IsNullOrEmpty(key)
                            && code.StartsWith(
                                "O_", StringComparison.OrdinalIgnoreCase))
                        key = code;
                    if (!string.IsNullOrEmpty(key))
                    {
                        if (_optionByClosure.Count > 512)
                            _optionByClosure.Clear();
                        _optionByClosure[__3] = new OptionIdentity {
                            Key = key,
                            Text = text
                        };
                    }
                }
                if (string.IsNullOrEmpty(key))
                {
                    if (code.Length == 0) return;
                    LogBranchEvent("menu_option_unmapped",
                        "\"text\":\"" + Escape(text) + "\"");
                }
            }
            catch (Exception error)
            {
                RecordBranchCaptureError("menu_option", error);
            }
        }

        static void CaptureMenuClosure(object __1)
        {
            NoteChoiceHook("menu_select");
            try
            {
                OptionIdentity info = null;
                lock (_choiceMapLock)
                {
                    if (__1 != null)
                    {
                        _optionByClosure.TryGetValue(__1, out info);
                        _optionByClosure.Remove(__1);
                    }
                }
                if (info != null)
                {
                    LogBranchEvent("menu_selected",
                        "\"key\":\"" + Escape(info.Key) +
                        "\",\"text\":\"" + Escape(info.Text) +
                        "\",\"mapped\":true");
                }
                else
                {
                    LogBranchEvent("menu_selected_unmapped",
                        "\"mapped\":false");
                }
            }
            catch (Exception error)
            {
                RecordBranchCaptureError("menu_select", error);
            }
        }

        static string NormalizeOptionEntry(string raw)
        {
            string text = (raw ?? "").TrimStart('~');
            string[] pieces = text.Split('+');
            if (pieces.Length == 4) text = pieces[1];
            int bar = text.IndexOf('|');
            if (bar >= 0) text = text.Substring(0, bar);
            return text == "x" ? "" : text.Trim();
        }

        static void CaptureDiceExecuteRoll(
                string[] __0, int __1, string __2)
        {
            NoteChoiceHook("dice_open");
            try
            {
                List<string> keys = new List<string>();
                if (__0 != null)
                {
                    for (int i = 0; i < __0.Length; i++)
                    {
                        keys.Add(NormalizeOptionEntry(__0[i]));
                    }
                }
                lock (_choiceMapLock)
                {
                    _diceKeys.Clear();
                    _diceKeys.AddRange(keys);
                    _diceHeader = __2 ?? "";
                    _diceKeysAt = UnixMilliseconds();
                }
                LogBranchEvent("dice_open",
                    "\"keys\":" + JsonStringList(keys) +
                    ",\"destiny_point\":" + __1 +
                    ",\"header\":\"" + Escape(__2 ?? "") + "\"");
            }
            catch (Exception error)
            {
                RecordBranchCaptureError("dice_open", error);
            }
        }

        static void CaptureDiceSetup(object __instance)
        {
            long now = UnixMilliseconds();
            lock (_choiceMapLock)
            {
                if (_diceKeysAt <= 0 || now - _diceKeysAt > 60000)
                {
                    _diceKeys.Clear();
                    _diceHeader = "";
                }
            }
            CaptureDiceState(__instance, "dice_setup");
        }

        static void CaptureDiceRoll(object __instance)
        {
            CaptureDiceState(__instance, "dice_roll");
        }

        static void CaptureDiceCheck(object __instance)
        {
            CaptureDiceState(__instance, "dice_check");
        }

        static void CaptureDiceState(
                object instance, string kind)
        {
            NoteChoiceHook(kind);
            try
            {
                if (instance == null) return;
                Type type = instance.GetType();
                int selection = GetFieldInt(
                    type, instance, "_resultSelection");
                int rangeIndex = GetFieldInt(
                    type, instance, "_currentDiceRangeIndex");
                int resultCount = GetFieldInt(
                    type, instance, "_resultCount");
                string header = GetFieldString(type, instance, "_header");
                List<string> keys = new List<string>();
                lock (_choiceMapLock)
                {
                    keys.AddRange(_diceKeys);
                    if (string.IsNullOrEmpty(header)) header = _diceHeader;
                }
                int index = selection >= 1 && selection <= keys.Count
                    ? selection - 1 : -1;
                string key = index >= 0 && index < keys.Count
                    ? keys[index] : "";
                LogBranchEvent(kind,
                    "\"selection\":" + selection +
                    ",\"index\":" + index +
                    ",\"key\":\"" + Escape(key) +
                    "\",\"result_count\":" + resultCount +
                    ",\"range_index\":" + rangeIndex +
                    ",\"header\":\"" + Escape(header ?? "") + "\"");
            }
            catch (Exception error)
            {
                RecordBranchCaptureError(kind, error);
            }
        }

        static void CaptureDiceStart(object __instance)
        {
            CaptureDiceState(__instance, "dice_start");
        }

        static void CaptureDiceRestart(object __instance)
        {
            CaptureDiceState(__instance, "dice_restart");
        }

        static void CaptureDiceConfirm(object __instance)
        {
            CaptureDiceState(__instance, "dice_confirm");
        }

        static void CaptureDiceFate(object __instance)
        {
            CaptureDiceState(__instance, "dice_fate");
        }

        static void Patch()
        {
            Harmony h = new Harmony("com.lom.voicespy");
            int n = 0;
            n += PatchOne(h, "Fungus.SayDialog:Say");
            n += PatchOne(h, "Fungus.SayDialog:DoSay");
            n += PatchOne(h, "Mortal.Core.CustomSayDialog:DoSay");
            n += PatchBattle(h, "Mortal.Combat.CombatDialogUI:Say");
            n += PatchPlan(h, "Mortal.Combat.CombatEventActionDialog:Action");
            n += PatchPool(h, "Mortal.Combat.CombatStatController:SetTalkingDialog");
            if (_debugEnabled)
            {
                n += PatchBlock(h, "Fungus.Block:Execute");
                n += PatchScript(h, "MoonSharp.Interpreter.Script:DoString");
                n += PatchScript(h, "MoonSharp.Interpreter.Script:LoadString");
            }
            int observed = 0;
            observed += PatchChoiceCapture(h);
            Instance.Logger.LogInfo("[LomVoice] hooks installed: " + n);
            Instance.Logger.LogInfo(
                "[LomVoice] choice capture hooks: " + observed);
            if (n < 6)
                Instance.Logger.LogWarning(
                    "[LomVoice] required hooks incomplete, see plugin_runtime.json");
        }

        static VoiceSpy Instance
        {
            get { return _instance; }
        }
        static VoiceSpy _instance;

        static readonly string[] TALK_FIELDS = {
            "NormalTalk", "GoodTalk", "BadTalk", "StopAction",
            "StopTalk", "TalkAttacked", "Coward"
        };

        static int PatchPool(Harmony h, string spec)
        {
            try
            {
                MethodInfo target = AccessTools.Method(spec);
                if (target == null)
                {
                    RecordHook(spec, "method_not_found");
                    return 0;
                }
                MethodInfo post = typeof(VoiceSpy).GetMethod("PoolPostfix", BindingFlags.Static | BindingFlags.NonPublic);
                InvokePatch(h, target, new HarmonyMethod(post));
                bool ok = VerifyHook(h, target);
                RecordHook(spec, ok ? "patched" : "patch_not_verified");
                return ok ? 1 : 0;
            }
            catch (Exception e)
            {
                RecordHook(spec, "failed:" + e.Message);
                Debug.LogWarning("[LomVoice] patch " + spec + " failed: " + e.Message);
                return 0;
            }
        }

        // 某角色设定台词池时，把整个池子写进计划文件
        static void PoolPostfix(object __instance)
        {
            try
            {
                if (__instance == null || _planSw == null) return;
                Type t = __instance.GetType();

                // 说话人：本地化角色名（唐升 / 赵活 …）
                string spk = null;
                PropertyInfo pn = t.GetProperty("CharacterName", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                if (pn != null)
                {
                    try { spk = pn.GetValue(__instance, null) as string; }
                    catch { spk = null; }
                }
                if (string.IsNullOrEmpty(spk))
                {
                    FieldInfo fp = t.GetField("_combatDialogPrefix", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                    if (fp != null) spk = fp.GetValue(__instance) as string;
                }
                if (string.IsNullOrEmpty(spk)) return;

                // 文本：池里存的是键（A001…），要用 GetCombatTalkDialog 转成台词
                MethodInfo mGet = t.GetMethod("GetCombatTalkDialog",
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance,
                    null, new Type[] { typeof(string) }, null);

                object dialog = GetField(t, __instance, "_talkingDialog");
                if (dialog == null) return;
                Type dt = dialog.GetType();

                int seq = 0;
                foreach (string fname in TALK_FIELDS)
                {
                    Array arr = GetField(dt, dialog, fname) as Array;
                    if (arr == null) continue;
                    foreach (object v in arr)
                    {
                        string key = v as string;
                        if (string.IsNullOrEmpty(key)) continue;
                        string text = key;
                        if (mGet != null)
                        {
                            try { text = mGet.Invoke(__instance, new object[] { key }) as string; }
                            catch { text = key; }
                        }
                        if (string.IsNullOrEmpty(text)) continue;
                        text = text.Trim();
                        if (text.Length == 0 || text == key) continue;
                        string line = "{\"seq\":" + seq + ",\"speaker\":\"" + Escape(spk) +
                                      "\",\"text\":\"" + Escape(text) + "\",\"kind\":1,\"pool\":\"" + fname + "\"}";
                        lock (_lock) { _planSw.WriteLine(line); }
                        seq++;
                    }
                }
            }
            catch { }
        }

        static StreamWriter _planSw;
        static string _planPath;

        static int PatchPlan(Harmony h, string spec)
        {
            try
            {
                MethodInfo target = AccessTools.Method(spec);
                if (target == null)
                {
                    RecordHook(spec, "method_not_found");
                    return 0;
                }
                MethodInfo post = typeof(VoiceSpy).GetMethod("PlanPostfix", BindingFlags.Static | BindingFlags.NonPublic);
                InvokePatch(h, target, new HarmonyMethod(post));
                bool ok = VerifyHook(h, target);
                RecordHook(spec, ok ? "patched" : "patch_not_verified");
                return ok ? 1 : 0;
            }
            catch (Exception e)
            {
                RecordHook(spec, "failed:" + e.Message);
                Debug.LogWarning("[LomVoice] patch " + spec + " failed: " + e.Message);
                return 0;
            }
        }

        // 战斗对白开始时，把整段对白排进计划文件
        static void PlanPostfix(object __instance)
        {
            try
            {
                if (__instance == null || _planSw == null) return;
                Type t = __instance.GetType();
                FieldInfo f = t.GetField("_dialogs", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                if (f == null) return;
                System.Collections.IEnumerable list = f.GetValue(__instance) as System.Collections.IEnumerable;
                if (list == null) return;

                int seq = 0;
                foreach (object item in list)
                {
                    if (item == null) continue;
                    Type it = item.GetType();
                    string text = GetFieldString(it, item, "_text");
                    if (string.IsNullOrEmpty(text)) continue;
                    text = text.Trim();
                    if (text.Length == 0) continue;

                    int kind = GetFieldInt(it, item, "_character");
                    string spk = "";
                    if (kind == 9) spk = "旁白";
                    else spk = ResolveItemSpeaker(it, item);
                    if (kind != 9 && string.IsNullOrEmpty(spk))
                        spk = (kind == 3 || kind == 4) ? "__enemy__" : "__ally__";

                    string line = "{\"seq\":" + seq + ",\"speaker\":\"" + Escape(spk) +
                                  "\",\"text\":\"" + Escape(text) + "\",\"kind\":" + kind + "}";
                    lock (_lock) { _planSw.WriteLine(line); }
                    seq++;
                }
            }
            catch { }
        }

        static object GetField(Type t, object inst, string name)
        {
            FieldInfo f = t.GetField(name, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            return f == null ? null : f.GetValue(inst);
        }

        static string ResolveItemSpeaker(Type it, object item)
        {
            object ck = GetField(it, item, "_characterKey");
            if (ck != null)
            {
                Type ct = ck.GetType();
                PropertyInfo pv = ct.GetProperty("Value");
                string v = pv != null ? (pv.GetValue(ck, null) as string) : null;
                if (!string.IsNullOrEmpty(v)) return v;
                PropertyInfo pk = ct.GetProperty("Key");
                string k = pk != null ? (pk.GetValue(ck, null) as string) : null;
                if (!string.IsNullOrEmpty(k)) return k;
            }
            object img = GetField(it, item, "_characterImage");
            if (img != null)
            {
                PropertyInfo pn = img.GetType().GetProperty("name");
                string n = pn != null ? (pn.GetValue(img, null) as string) : null;
                if (!string.IsNullOrEmpty(n))
                {
                    int us = n.IndexOf('_');
                    return us > 0 ? n.Substring(0, us) : n;
                }
            }
            return "";
        }

        static string GetFieldString(Type t, object inst, string name)
        {
            object v = GetField(t, inst, name);
            return v as string;
        }

        static int GetFieldInt(Type t, object inst, string name)
        {
            object v = GetField(t, inst, name);
            if (v == null) return 0;
            try { return Convert.ToInt32(v); } catch { return 0; }
        }

        // 战斗中的对话气泡：Mortal.Combat.CombatDialogUI.Say(name, text, sprite)
        static int PatchBattle(Harmony h, string spec)
        {
            try
            {
                MethodInfo target = AccessTools.Method(spec);
                if (target == null)
                {
                    RecordHook(spec, "method_not_found");
                    return 0;
                }
                MethodInfo post = typeof(VoiceSpy).GetMethod("BattlePostfix", BindingFlags.Static | BindingFlags.NonPublic);
                InvokePatch(h, target, new HarmonyMethod(post));
                bool ok = VerifyHook(h, target);
                RecordHook(spec, ok ? "patched" : "patch_not_verified");
                return ok ? 1 : 0;
            }
            catch (Exception e)
            {
                RecordHook(spec, "failed:" + e.Message);
                Debug.LogWarning("[LomVoice] patch " + spec + " failed: " + e.Message);
                return 0;
            }
        }

        static void BattlePostfix(string name, string text)
        {
            try
            {
                if (text == null) return;
                text = text.Trim();
                if (text.Length == 0) return;

                DateTime now = DateTime.UtcNow;
                string sig = "B|" + (name ?? "") + "|" + text;
                if (_lastText != null && _lastText == sig && (now - _lastAt).TotalMilliseconds < 400) return;
                _lastText = sig;
                _lastAt = now;

                string scene = "";
                try { scene = UnityEngine.SceneManagement.SceneManager.GetActiveScene().name; }
                catch { }

                Enqueue(BuildJson(now, name ?? "", text, scene, "combat[]dlg[battle]"));
            }
            catch { }
        }

        static int PatchOne(Harmony h, string spec)
        {
            try
            {
                MethodInfo target = AccessTools.Method(spec);
                if (target == null)
                {
                    RecordHook(spec, "method_not_found");
                    return 0;
                }
                MethodInfo pre = typeof(VoiceSpy).GetMethod("Postfix", BindingFlags.Static | BindingFlags.NonPublic);
                InvokePatch(h, target, new HarmonyMethod(pre));
                bool ok = VerifyHook(h, target);
                RecordHook(spec, ok ? "patched" : "patch_not_verified");
                return ok ? 1 : 0;
            }
            catch (Exception e)
            {
                RecordHook(spec, "failed:" + e.Message);
                Debug.LogWarning("[LomVoice] patch " + spec + " failed: " + e.Message);
                return 0;
            }
        }

        // Harmony 2.2 / 2.10 have different Patch() overload sets; pick one at runtime.
        static void InvokePatch(Harmony h, MethodInfo target, HarmonyMethod pre)
        {
            MethodInfo[] all = typeof(Harmony).GetMethods(BindingFlags.Public | BindingFlags.Instance);
            MethodInfo best = null;
            for (int i = 0; i < all.Length; i++)
            {
                MethodInfo m = all[i];
                if (m.Name != "Patch") continue;
                ParameterInfo[] ps = m.GetParameters();
                if (ps.Length < 3) continue;
                if (ps[0].ParameterType != typeof(MethodBase)) continue;
                if (ps[1].ParameterType != typeof(HarmonyMethod)) continue;
                if (best == null || ps.Length > best.GetParameters().Length) best = m;
            }
            if (best == null) throw new Exception("no usable Harmony.Patch overload");
            ParameterInfo[] bp = best.GetParameters();
            object[] args = new object[bp.Length];
            args[0] = target;
            args[1] = pre;
            best.Invoke(h, args);
        }

        // 在 Say() 执行完之后再抓：此时立绘已经换成当前角色
        static void Postfix(object __instance, string text)
        {
            try
            {
                if (text == null) return;
                text = text.Trim();
                if (text.Length == 0) return;
                text = SpeechCaptureText(text);
                if (text.Length == 0) return;

                DateTime now = DateTime.UtcNow;
                string speaker = ResolveSpeaker(__instance);
                string sig = "S|" + (speaker ?? "") + "|" + text;
                if (_lastText != null && _lastText == sig && (now - _lastAt).TotalMilliseconds < 400) return;
                _lastText = sig;
                _lastAt = now;

                string art = ResolveArt(__instance);
                string scene = "";
                try { scene = UnityEngine.SceneManagement.SceneManager.GetActiveScene().name; }
                catch { }
                long dialogueAt = UnixMilliseconds(now);
                lock (_autoAdvanceLock)
                {
                    _lastDialogueAt = dialogueAt;
                }

                Enqueue(BuildJson(now, speaker, text, scene, art));
                if (_debugEnabled)
                {
                    DumpStoryScript();
                    DumpStoryDebug();
                    DumpCallStack();
                    if (_stackDumps >= 2) { DumpLuaTexts(); DumpLocalization(); }
                }
            }
            catch { }
        }

        static string ResolveSpeaker(object dlg)
        {
            try
            {
                if (dlg == null) return "";
                // HRS 等剧情 MOD 会先 setcharacter，再通过 SetCharacterName
                // 临时显示别名、群体名或占位名。配音身份必须优先取画面
                // 上实际显示的说话人，底层 SpeakingCharacter 只作回退。
                if (_nameTextField == null)
                {
                    _nameTextField = dlg.GetType().GetField(
                        "nameText",
                        BindingFlags.Public | BindingFlags.NonPublic
                        | BindingFlags.Instance);
                }
                if (_nameTextField != null)
                {
                    object t = _nameTextField.GetValue(dlg);
                    if (t != null)
                    {
                        PropertyInfo p = t.GetType().GetProperty(
                            "text",
                            BindingFlags.Public | BindingFlags.Instance);
                        if (p != null)
                        {
                            string shown = p.GetValue(t, null) as string;
                            if (!string.IsNullOrEmpty(shown)) return shown.Trim();
                        }
                    }
                }
                if (_speakingProp == null)
                {
                    _speakingProp = dlg.GetType().GetProperty("SpeakingCharacter", BindingFlags.Public | BindingFlags.Instance);
                }
                object ch = _speakingProp != null ? _speakingProp.GetValue(dlg, null) : null;
                if (ch != null)
                {
                    if (_charNameProp == null)
                    {
                        _charNameProp = ch.GetType().GetProperty("NameText", BindingFlags.Public | BindingFlags.Instance);
                    }
                    if (_charNameProp != null)
                    {
                        string n = _charNameProp.GetValue(ch, null) as string;
                        if (!string.IsNullOrEmpty(n)) return n.Trim();
                    }
                }
            }
            catch { }
            return "";
        }

        static string ResolveArt(object dlg)
        {
            try
            {
                if (dlg == null) return "";
                object ch = null;
                if (_speakingProp != null) ch = _speakingProp.GetValue(dlg, null);
                string a = ch != null ? SpriteOf(ch) : "";
                string b = SpriteOf(dlg);
                return ("ch[" + a + "]dlg[" + b + "]vis[" + ScanVisual(dlg) + "]");
            }
            catch { return ""; }
        }

        static bool IsNoise(string go)
        {
            if (string.IsNullOrEmpty(go)) return true;
            if (go.StartsWith("StatModifyIcon")) return true;
            if (go.StartsWith("Avatar")) return true;
            if (go.StartsWith("Frame")) return true;
            if (go.StartsWith("ItemImage")) return true;
            if (go.StartsWith("Image_")) return true;
            if (go.StartsWith("Text")) return true;
            return false;
        }

        static string DumpFields(object o, string tag, int max)
        {
            var sb = new StringBuilder(256);
            if (o == null) return tag + ":null";
            int n = 0;
            Type t = o.GetType();
            while (t != null && t != typeof(object) && n < max)
            {
                FieldInfo[] fs;
                try { fs = t.GetFields(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly); }
                catch { break; }
                foreach (FieldInfo f in fs)
                {
                    if (n >= max) break;
                    try
                    {
                        Type ft = f.FieldType;
                        object v = f.GetValue(o);
                        if (v == null) continue;
                        string s;
                        if (ft == typeof(string)) s = (string)v;
                        else if (ft == typeof(int) || ft == typeof(float) || ft == typeof(bool) || ft.IsEnum) s = v.ToString();
                        else continue;
                        if (s == null) continue;
                        if (s.Length > 24) s = s.Substring(0, 24);
                        if (s.Length == 0) continue;
                        sb.Append(f.Name).Append('=').Append(s).Append(';');
                        n++;
                    }
                    catch { }
                }
                t = t.BaseType;
            }
            return tag + ":[" + sb.ToString() + "]";
        }

        static string ScanVisual(object dlg)
        {
            string face = "";
            string pos = "";
            try
            {
                object ch = null;
                try { if (_speakingProp != null) ch = _speakingProp.GetValue(dlg, null); } catch { }
                if (ch != null)
                {
                    Type t = ch.GetType();
                    BindingFlags bf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance;
                    try
                    {
                        FieldInfo f1 = t.GetField("_originPortrait", bf);
                        if (f1 != null)
                        {
                            object v = f1.GetValue(ch);
                            if (v != null) face = v.ToString();
                        }
                    }
                    catch { }
                    try
                    {
                        FieldInfo f2 = t.GetField("portraitsFace", bf);
                        if (f2 != null)
                        {
                            object v = f2.GetValue(ch);
                            if (v != null) pos = v.ToString();
                        }
                    }
                    catch { }
                }
            }
            catch { }
            string obj = "";
            try
            {
                object ch2 = null;
                if (_speakingProp != null) ch2 = _speakingProp.GetValue(dlg, null);
                UnityEngine.Object uo = ch2 as UnityEngine.Object;
                if (uo != null) obj = uo.name;
            }
            catch { }
            return "face=" + face + ";pos=" + pos + ";obj=" + obj;
        }
        static string SpriteOf(object o)
        {
            if (o == null) return "";
            var names = new System.Collections.Generic.List<string>();
            Type t = o.GetType();
            try
            {
                foreach (PropertyInfo p in t.GetProperties(BindingFlags.Public | BindingFlags.Instance))
                {
                    try
                    {
                        string s = NameOfValue(p.GetValue(o, null));
                        if (s != null) names.Add(p.Name + "=" + s);
                    }
                    catch { }
                }
                foreach (FieldInfo f in t.GetFields(BindingFlags.Public | BindingFlags.Instance))
                {
                    try
                    {
                        string s = NameOfValue(f.GetValue(o));
                        if (s != null) names.Add(f.Name + "=" + s);
                    }
                    catch { }
                }
            }
            catch { }
            return string.Join(",", names.ToArray());
        }

        static string NameOfValue(object v)
        {
            if (v == null) return null;
            if (v is UnityEngine.Sprite) return ((UnityEngine.Sprite)v).name;
            Type vt = v.GetType();
            if (vt.FullName == "UnityEngine.UI.Image")
            {
                PropertyInfo sp = vt.GetProperty("sprite");
                if (sp != null)
                {
                    object s = sp.GetValue(v, null);
                    if (s is UnityEngine.Sprite) return ((UnityEngine.Sprite)s).name;
                }
            }
            return null;
        }


        static int PatchBlock(Harmony h, string spec)
        {
            try
            {
                MethodInfo target = AccessTools.Method(spec);
                if (target == null) return 0;
                MethodInfo pre = typeof(VoiceSpy).GetMethod("BlockPrefix", BindingFlags.Static | BindingFlags.NonPublic);
                InvokePatch(h, target, new HarmonyMethod(pre));
                return 1;
            }
            catch { return 0; }
        }

        // 对话块开始执行时，把这一块后面所有 Say 台词一次性导出，供外部预渲染
        static void Dbg(string msg)
        {
            try
            {
                if (_debugCount++ > 12) return;
                string dp = Path.Combine(Path.GetDirectoryName(_path), "block_debug.txt");
                File.AppendAllText(dp, msg + "\n", new UTF8Encoding(false));
            }
            catch { }
        }

        static void BlockPrefix(object __instance)
        {
            try
            {
                if (__instance == null) { Dbg("block=null"); return; }
                Type bt = __instance.GetType();

                object raw = null;
                string usedField = "";
                foreach (string fn in new string[] { "commandList", "commands", "_commandList", "CommandList" })
                {
                    FieldInfo f = bt.GetField(fn, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                    if (f != null) { raw = f.GetValue(__instance); usedField = fn; break; }
                    PropertyInfo pp = bt.GetProperty(fn, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                    if (pp != null) { raw = pp.GetValue(__instance, null); usedField = fn; break; }
                }

                System.Collections.IEnumerable list = raw as System.Collections.IEnumerable;
                int total = 0;
                string typeNames = "";
                if (list != null)
                {
                    foreach (object c in list)
                    {
                        total++;
                        if (total <= 8) typeNames += (c == null ? "null" : c.GetType().Name) + ",";
                    }
                }

                Dbg("block=" + bt.Name + " field=" + (raw == null ? "MISSING" : usedField)
                      + " items=" + total + " types=" + typeNames);

                if (list == null) return;

                StringBuilder arr = new StringBuilder(1024);
                int n = 0;
                foreach (object cmd in list)
                {
                    if (cmd == null || n >= 60) continue;
                    Type ct = cmd.GetType();
                    if (ct.Name.IndexOf("Say", StringComparison.Ordinal) < 0) continue;

                    string text = "";
                    foreach (string fn in new string[] { "storyText", "text", "StoryText" })
                    {
                        FieldInfo sf = ct.GetField(fn, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                        if (sf == null) continue;
                        try { text = sf.GetValue(cmd) as string; } catch { }
                        if (!string.IsNullOrEmpty(text)) break;
                        PropertyInfo sp = ct.GetProperty(fn, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                        if (sp != null) { try { text = sp.GetValue(cmd, null) as string; } catch { } }
                        if (!string.IsNullOrEmpty(text)) break;
                    }
                    if (string.IsNullOrEmpty(text)) continue;
                    text = text.Replace("\r", " ").Replace("\n", " ").Trim();
                    if (text.Length == 0) continue;

                    string spk = "";
                    try
                    {
                        FieldInfo chf = ct.GetField("character", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                        object ch = chf != null ? chf.GetValue(cmd) : null;
                        if (ch != null)
                        {
                            PropertyInfo np = ch.GetType().GetProperty("NameText", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                            if (np != null) spk = np.GetValue(ch, null) as string;
                        }
                    }
                    catch { }
                    if (spk == null) spk = "";
                    spk = spk.Replace("\r", " ").Replace("\n", " ").Trim();

                    if (arr.Length > 0) arr.Append(',');
                    arr.Append("{\"spk\":\"").Append(Escape(spk)).Append("\",\"text\":\"").Append(Escape(text)).Append("\"}");
                    n++;
                }

                if (n == 0) return;
                Dbg("emitted " + n + " say lines");

                StringBuilder sb = new StringBuilder(1024);
                sb.Append("{\"t\":");
                sb.Append((long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds);
                sb.Append(",\"block\":\"").Append(Escape("blk")).Append("\",\"lines\":[");
                sb.Append(arr.ToString());
                sb.Append("]}");
                lock (_lookQueue)
                {
                    if (_lookQueue.Count > 64) _lookQueue.Clear();
                    _lookQueue.Enqueue(sb.ToString());
                }
                _signal.Set();
            }
            catch (Exception e) { Dbg("exception " + e.GetType().Name + " " + e.Message); }
        }


        static string _lastScriptDump = "";

        static void DumpStoryScript()
        {
            try
            {
                foreach (System.Reflection.Assembly asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type st = null;
                    try { st = asm.GetType("Mortal.Core.Story"); } catch { }
                    if (st == null) continue;

                    BindingFlags bf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static;
                    object val = null;
                    try
                    {
                        PropertyInfo p = st.GetProperty("CurrentStoryScript", bf);
                        if (p != null) val = p.GetValue(null, null);
                        if (val == null)
                        {
                            FieldInfo f = st.GetField("_currentStoryScript", bf);
                            if (f != null) val = f.GetValue(null);
                        }
                    }
                    catch { }
                    if (val == null) continue;

                    string s = val as string;
                    if (s == null)
                    {
                        try { s = val.ToString(); } catch { }
                    }
                    if (string.IsNullOrEmpty(s) || s.Length < 20) continue;
                    if (s == _lastScriptDump) continue;
                    _lastScriptDump = s;

                    string dp = Path.Combine(Path.GetDirectoryName(_path), "story_script.txt");
                    File.WriteAllText(dp, s, new UTF8Encoding(false));
                    return;
                }
            }
            catch { }
        }


        static bool _storyDebugDone = false;

        static void DumpStoryDebug()
        {
            if (_storyDebugDone) return;
            _storyDebugDone = true;
            try
            {
                StringBuilder sb = new StringBuilder(4096);
                foreach (System.Reflection.Assembly asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type[] types;
                    try { types = asm.GetTypes(); }
                    catch { continue; }
                    foreach (Type t in types)
                    {
                        try
                        {
                            string tn = t.Name;
                            if (tn.IndexOf("Story", StringComparison.Ordinal) < 0) continue;
                            sb.Append("== ").Append(t.FullName).Append("\n");
                            BindingFlags bf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static;
                            foreach (PropertyInfo p in t.GetProperties(bf))
                            {
                                sb.Append("  prop ").Append(p.PropertyType.Name).Append(' ').Append(p.Name);
                                try
                                {
                                    object v = p.GetValue(null, null);
                                    string s = v == null ? "null" : v.ToString();
                                    if (s != null && s.Length > 80) s = s.Substring(0, 80);
                                    sb.Append(" = ").Append(s);
                                }
                                catch (Exception e) { sb.Append(" !").Append(e.GetType().Name); }
                                sb.Append("\n");
                            }
                            foreach (FieldInfo f in t.GetFields(bf))
                            {
                                sb.Append("  field ").Append(f.FieldType.Name).Append(' ').Append(f.Name);
                                try
                                {
                                    object v = f.GetValue(null);
                                    string s = v == null ? "null" : v.ToString();
                                    if (s != null && s.Length > 80) s = s.Substring(0, 80);
                                    sb.Append(" = ").Append(s);
                                }
                                catch (Exception e) { sb.Append(" !").Append(e.GetType().Name); }
                                sb.Append("\n");
                            }
                        }
                        catch { }
                    }
                }
                string dp = Path.Combine(Path.GetDirectoryName(_path), "story_debug.txt");
                File.WriteAllText(dp, sb.ToString(), new UTF8Encoding(false));
            }
            catch { }
        }


        static int _stackDumps = 0;

        static void DumpCallStack()
        {
            if (_stackDumps >= 6) return;
            try
            {
                System.Diagnostics.StackTrace st = new System.Diagnostics.StackTrace(true);
                StringBuilder sb = new StringBuilder(1024);
                sb.Append("---- call #").Append(_stackDumps).Append("\n");
                int n = 0;
                for (int i = 0; i < st.FrameCount && n < 10; i++)
                {
                    System.Diagnostics.StackFrame f = st.GetFrame(i);
                    MethodBase mb = f.GetMethod();
                    if (mb == null) continue;
                    Type dt = mb.DeclaringType;
                    string dn = dt == null ? "?" : dt.FullName;
                    if (dn.StartsWith("System.") || dn.StartsWith("UnityEngine.") || dn == "?") continue;
                    sb.Append("  ").Append(dn).Append('.').Append(mb.Name).Append("\n");
                    n++;
                }
                string dp = Path.Combine(Path.GetDirectoryName(_path), "callstack_debug.txt");
                File.AppendAllText(dp, sb.ToString(), new UTF8Encoding(false));
                _stackDumps++;
            }
            catch { }
        }


        static int _scriptDumps = 0;

        // MoonSharp 加载 Lua 源码时把整段脚本存下来
        static void ScriptPrefix(object __instance, string code)
        {
            try
            {
                if (string.IsNullOrEmpty(code) || code.Length < 40) return;
                if (_scriptDumps > 40) return;
                string dir = Path.GetDirectoryName(_path);
                string fp = Path.Combine(dir, "lua_scripts.lua");
                StringBuilder sb = new StringBuilder(code.Length + 128);
                sb.Append("\n\n---- SCRIPT #").Append(_scriptDumps).Append(" len=").Append(code.Length).Append(" ----\n");
                sb.Append(code);
                File.AppendAllText(fp, sb.ToString(), new UTF8Encoding(false));
                _scriptDumps++;
            }
            catch { }
        }

        static int PatchScript(Harmony h, string spec)
        {
            try
            {
                MethodInfo target = AccessTools.Method(spec);
                if (target == null) return 0;
                MethodInfo pre = typeof(VoiceSpy).GetMethod("ScriptPrefix", BindingFlags.Static | BindingFlags.NonPublic);
                InvokePatch(h, target, new HarmonyMethod(pre));
                return 1;
            }
            catch { return 0; }
        }


        static bool _luaTextDone = false;

        static object FindInstance(Type t)
        {
            BindingFlags sf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static;
            foreach (string pn in new string[] { "Instance", "instance", "Current" })
            {
                PropertyInfo p = t.GetProperty(pn, sf);
                if (p != null) { try { object v = p.GetValue(null, null); if (v != null) return v; } catch { } }
            }
            foreach (string fn in new string[] { "_instance", "instance", "Instance" })
            {
                FieldInfo f = t.GetField(fn, sf);
                if (f != null) { try { object v = f.GetValue(null); if (v != null) return v; } catch { } }
            }
            return null;
        }


        static int DumpObjectDicts(object obj, string label, StringBuilder log, StringBuilder dump, int depth)
        {
            int pairs = 0;
            if (obj == null || depth > 2) return 0;
            Type t = obj.GetType();
            BindingFlags bf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance;
            foreach (FieldInfo f in t.GetFields(bf))
            {
                try
                {
                    object v = f.GetValue(obj);
                    if (v == null) continue;
                    System.Collections.IDictionary d = v as System.Collections.IDictionary;
                    if (d != null)
                    {
                        log.Append("  [").Append(label).Append("] dict ").Append(f.Name).Append(" count=").Append(d.Count).Append("\n");
                        foreach (System.Collections.DictionaryEntry e in d)
                        {
                            string k = e.Key == null ? "" : e.Key.ToString();
                            string val = "";
                            if (e.Value != null)
                            {
                                val = e.Value as string;
                                if (val == null)
                                {
                                    try
                                    {
                                        PropertyInfo tp = e.Value.GetType().GetProperty("text");
                                        if (tp != null) val = tp.GetValue(e.Value, null) as string;
                                    }
                                    catch { }
                                    if (val == null) val = e.Value.ToString();
                                }
                            }
                            if (string.IsNullOrEmpty(k) || string.IsNullOrEmpty(val)) continue;
                            dump.Append(k).Append('\t').Append(val.Replace("\r", " ").Replace("\n", " ")).Append('\n');
                            pairs++;
                        }
                        continue;
                    }
                    string ns = v.GetType().Namespace ?? "";
                    if (ns.StartsWith("UnityEngine") || ns.StartsWith("Unity.") || ns.StartsWith("System"))
                    {
                        log.Append("    skip ").Append(f.Name).Append(" (").Append(ns).Append(")\n");
                        continue;
                    }
                    pairs += DumpObjectDicts(v, label + "." + f.Name, log, dump, depth + 1);
                }
                catch { }
            }
            return pairs;
        }


        static bool _locDone = false;

        static object GetMemberValue(object obj, string name)
        {
            if (obj == null) return null;
            Type t = obj.GetType();
            BindingFlags bf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static;
            try
            {
                FieldInfo f = t.GetField(name, bf);
                if (f != null) return f.GetValue(f.IsStatic ? null : obj);
            }
            catch { }
            try
            {
                PropertyInfo p = t.GetProperty(name, bf);
                if (p != null) return p.GetValue(p.GetGetMethod(true).IsStatic ? null : obj, null);
            }
            catch { }
            return null;
        }

        static void DumpLocalization()
        {
            if (_locDone) return;
            _locDone = true;
            try
            {
                StringBuilder log = new StringBuilder(8192);
                StringBuilder dump = new StringBuilder(262144);
                int pairs = 0;

                object locMgr = null;
                Type locType = null;

                foreach (System.Reflection.Assembly asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type[] types;
                    try { types = asm.GetTypes(); } catch { continue; }
                    foreach (Type t in types)
                    {
                        if (t.Name != "LocalizationManager") continue;
                        locType = t;
                        locMgr = FindInstance(t);
                        if (locMgr == null)
                        {
                            // 从 LuaManager 里取
                            foreach (Type lt in types)
                            {
                                if (lt.Name.IndexOf("LuaManager", StringComparison.Ordinal) < 0) continue;
                                object lm = FindInstance(lt);
                                locMgr = GetMemberValue(lm, "_localizationManager");
                                if (locMgr != null) break;
                            }
                        }
                    }
                }

                log.Append("locType=").Append(locType == null ? "null" : locType.FullName)
                   .Append(" inst=").Append(locMgr == null ? "null" : "ok").Append("\n");

                if (locMgr != null)
                {
                    BindingFlags bf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance;
                    foreach (FieldInfo f in locMgr.GetType().GetFields(bf))
                    {
                        object v = null;
                        try { v = f.GetValue(locMgr); } catch { }
                        log.Append("  field ").Append(f.FieldType.Name).Append(' ').Append(f.Name)
                           .Append(" = ").Append(v == null ? "null" : v.GetType().Name).Append("\n");
                        System.Collections.IDictionary d = v as System.Collections.IDictionary;
                        if (d != null)
                        {
                            log.Append("    dict count=").Append(d.Count).Append("\n");
                            foreach (System.Collections.DictionaryEntry e in d)
                            {
                                string k = e.Key == null ? "" : e.Key.ToString();
                                string val = "";
                                if (e.Value != null)
                                {
                                    val = e.Value as string;
                                    if (val == null)
                                    {
                                        try
                                        {
                                            PropertyInfo tp = e.Value.GetType().GetProperty("text");
                                            if (tp != null) val = tp.GetValue(e.Value, null) as string;
                                        }
                                        catch { }
                                        if (val == null) val = e.Value.ToString();
                                    }
                                }
                                if (string.IsNullOrEmpty(k) || string.IsNullOrEmpty(val)) continue;
                                dump.Append(k).Append('\t').Append(val.Replace("\r", " ").Replace("\n", " ")).Append('\n');
                                pairs++;
                            }
                        }
                    }
                }

                object resolver = GetMemberValue(locMgr, "<LocaleResolver>k__BackingField");
                log.Append("resolver=").Append(resolver == null ? "null" : resolver.GetType().FullName).Append("\n");
                if (resolver != null)
                {
                    pairs += DumpObjectDicts(resolver, "resolver", log, dump, 0);
                }

                string dir = Path.GetDirectoryName(_path);
                File.WriteAllText(Path.Combine(dir, "loc_debug.txt"), log.ToString() + "\npairs=" + pairs, new UTF8Encoding(false));
                if (pairs > 0) File.WriteAllText(Path.Combine(dir, "story_text.tsv"), dump.ToString(), new UTF8Encoding(false));
            }
            catch { }
        }

        static void DumpLuaTexts()
        {
            if (_luaTextDone) return;
            try
            {
                StringBuilder log = new StringBuilder(4096);
                StringBuilder dump = new StringBuilder(65536);
                int dictCount = 0, pairs = 0;

                foreach (System.Reflection.Assembly asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type[] types;
                    try { types = asm.GetTypes(); } catch { continue; }
                    foreach (Type t in types)
                    {
                        if (t.Name.IndexOf("LuaManager", StringComparison.Ordinal) < 0) continue;
                        object inst = FindInstance(t);
                        log.Append("type ").Append(t.FullName).Append(" inst=").Append(inst == null ? "null" : "ok").Append("\n");

                        System.Collections.IEnumerable targets = new object[] { inst, null };
                        foreach (object obj in targets)
                        {
                            if (obj == null && inst == null) continue;
                            BindingFlags bf = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static;
                            FieldInfo[] fs = t.GetFields(bf);
                            foreach (FieldInfo f in fs)
                            {
                                try
                                {
                                    object v = f.IsStatic ? f.GetValue(null) : (inst == null ? null : f.GetValue(inst));
                                    if (v == null) continue;
                                    System.Collections.IDictionary d = v as System.Collections.IDictionary;
                                    log.Append("  field ").Append(f.Name).Append(" : ").Append(f.FieldType.Name);
                                    if (d == null) { log.Append("\n"); continue; }
                                    log.Append(" count=").Append(d.Count).Append("\n");
                                    dictCount++;
                                    foreach (System.Collections.DictionaryEntry e in d)
                                    {
                                        string k = e.Key == null ? "" : e.Key.ToString();
                                        string val = "";
                                        if (e.Value != null)
                                        {
                                            val = e.Value as string;
                                            if (val == null)
                                            {
                                                try
                                                {
                                                    PropertyInfo tp = e.Value.GetType().GetProperty("text");
                                                    if (tp != null) val = tp.GetValue(e.Value, null) as string;
                                                }
                                                catch { }
                                                if (val == null) val = e.Value.ToString();
                                            }
                                        }
                                        if (string.IsNullOrEmpty(k) || string.IsNullOrEmpty(val)) continue;
                                        dump.Append(k).Append('\t').Append(val.Replace("\r", " ").Replace("\n", " ")).Append('\n');
                                        pairs++;
                                    }
                                }
                                catch (Exception e2) { log.Append("  field ").Append(f.Name).Append(" !").Append(e2.GetType().Name).Append("\n"); }
                            }
                        }
                    }
                }

                int deepPairs = 0;
                foreach (System.Reflection.Assembly asm2 in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type[] ts2;
                    try { ts2 = asm2.GetTypes(); } catch { continue; }
                    foreach (Type t2 in ts2)
                    {
                        if (t2.Name.IndexOf("LuaManager", StringComparison.Ordinal) < 0) continue;
                        object inst2 = FindInstance(t2);
                        if (inst2 == null) continue;
                        deepPairs += DumpObjectDicts(inst2, t2.Name, log, dump, 0);
                    }
                }
                pairs += deepPairs;

                string dir = Path.GetDirectoryName(_path);
                File.WriteAllText(Path.Combine(dir, "lua_fields.txt"), log.ToString() + "\ndicts=" + dictCount + " pairs=" + pairs, new UTF8Encoding(false));
                if (pairs > 0) File.WriteAllText(Path.Combine(dir, "story_text.tsv"), dump.ToString(), new UTF8Encoding(false));
                _luaTextDone = true;
            }
            catch { }
        }

        static void Enqueue(string line)
        {
            lock (_lock)
            {
                if (_queue.Count > 256) _queue.Clear();
                _queue.Enqueue(line);
            }
            _signal.Set();
        }

        static string BuildJson(DateTime t, string speaker, string text, string scene, string art)
        {
            StringBuilder sb = new StringBuilder(256);
            sb.Append("{\"t\":");
            sb.Append(UnixMilliseconds(t));
            sb.Append(",\"speaker\":\"");
            sb.Append(Escape(speaker));
            sb.Append("\",\"text\":\"");
            sb.Append(Escape(text));
            sb.Append("\",\"scene\":\"");
            sb.Append(Escape(scene));
            sb.Append("\",\"art\":\"");
            sb.Append(Escape(art));
            sb.Append("\"}");
            return sb.ToString();
        }

        static string Escape(string s)
        {
            if (s == null) return "";
            StringBuilder sb = new StringBuilder(s.Length + 8);
            for (int i = 0; i < s.Length; i++)
            {
                char c = s[i];
                if (c == '"' || c == '\\') { sb.Append('\\'); sb.Append(c); }
                else if (c == '\n') sb.Append("\\n");
                else if (c == '\r') sb.Append("\\r");
                else if (c == '\t') sb.Append("\\t");
                else if (c < ' ') sb.Append(' ');
                else sb.Append(c);
            }
            return sb.ToString();
        }
    }
}
