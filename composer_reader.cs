using System;
using System.Collections.Generic;
using System.Linq;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Automation;

internal static class ComposerReader
{
    private static readonly Condition EditorFilter =
        new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Edit);
    private static readonly Condition ControlFilter = new OrCondition(
        new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button),
        new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Image),
        new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.ProgressBar));

    private static int[] Coordinates(Rect rect)
    {
        return new[] {
            (int)Math.Floor(rect.Left), (int)Math.Floor(rect.Top),
            (int)Math.Ceiling(rect.Right), (int)Math.Ceiling(rect.Bottom)
        };
    }

    private static ComposerAnchor FindComposer(long handle)
    {
        var root = AutomationElement.FromHandle(new IntPtr(handle));
        Rect frame = root.Current.BoundingRectangle;
        var candidates = new List<ComposerAnchor>();
        foreach (AutomationElement element in root.FindAll(TreeScope.Descendants, EditorFilter))
        {
            var editor = element.Current;
            Rect box = editor.BoundingRectangle;
            string[] classes = (editor.ClassName ?? "").Split((char[])null, StringSplitOptions.RemoveEmptyEntries);
            if (editor.IsOffscreen || box.IsEmpty || box.Width < 180 ||
                !classes.Contains("ProseMirror", StringComparer.OrdinalIgnoreCase))
                continue;

            var group = TreeWalker.ControlViewWalker.GetParent(element);
            if (group == null)
                continue;
            Rect surface = group.Current.BoundingRectangle;
            if (surface.IsEmpty || surface.Width > box.Width + 140 ||
                !frame.Contains(surface) || !surface.Contains(box) || surface.Bottom - box.Bottom > 110)
                continue;

            var controls = new List<int[]>();
            var toolbar = new List<Rect>();
            foreach (AutomationElement control in group.FindAll(TreeScope.Descendants, ControlFilter))
            {
                var item = control.Current;
                Rect rect = item.BoundingRectangle;
                if (item.IsOffscreen || rect.IsEmpty || rect.Width <= 0 || rect.Height <= 0 ||
                    !surface.IntersectsWith(rect))
                    continue;
                controls.Add(Coordinates(rect));
                if (item.ControlType == ControlType.Button && rect.Top >= box.Bottom - 3 &&
                    (item.ClassName ?? "").IndexOf("token-button-composer", StringComparison.OrdinalIgnoreCase) >= 0)
                    toolbar.Add(rect);
            }
            if (toolbar.Count < 2)
                continue;
            double lower = toolbar.Max(rect => rect.Bottom);
            var bottomRow = toolbar.Where(rect => Math.Abs(rect.Bottom - lower) <= 3).ToArray();
            if (bottomRow.Length < 2)
                continue;
            double upper = bottomRow.Max(rect => rect.Top);
            if (lower - upper < 20)
                continue;
            candidates.Add(new ComposerAnchor {
                composer = Coordinates(surface),
                row = new[] {
                    (int)Math.Ceiling(surface.Left), (int)Math.Ceiling(upper),
                    (int)Math.Floor(surface.Right), (int)Math.Floor(lower)
                },
                controls = controls,
                focused = editor.HasKeyboardFocus
            });
        }
        if (candidates.Count == 1)
            return candidates[0];
        var focused = candidates.Where(candidate => candidate.focused).ToArray();
        return focused.Length == 1 ? focused[0] : null;
    }

    private sealed class ComposerAnchor
    {
        public int[] composer { get; set; }
        public int[] row { get; set; }
        public List<int[]> controls { get; set; }
        public bool focused { get; set; }
    }

    [MTAThread]
    private static void Main()
    {
        var serializer = new JavaScriptSerializer();
        string line;
        while ((line = Console.ReadLine()) != null)
        {
            long handle;
            if (!long.TryParse(line, out handle) || handle <= 0)
                continue;
            ComposerAnchor anchor = null;
            try
            {
                anchor = FindComposer(handle);
            }
            catch (Exception)
            {
                // The window or its automation elements may have disappeared.
            }
            Console.WriteLine(serializer.Serialize(new { window = handle, anchor = anchor }));
        }
    }
}
