using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;

public sealed class NanoKvmProjector : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    private struct Rect
    {
        public int Left, Top, Right, Bottom;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Transform
    {
        public float X, M12, M13, M21, Y, M23, M31, M32, W;
    }

    private sealed class Surface : Form
    {
        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get
            {
                var parameters = base.CreateParams;
                parameters.ExStyle |= 0x08000000 | 0x00080000 | 0x00000080 | 0x00000020;
                return parameters;
            }
        }
    }

    [DllImport("Magnification.dll")] private static extern bool MagInitialize();
    [DllImport("Magnification.dll")] private static extern bool MagUninitialize();
    [DllImport("Magnification.dll")] private static extern bool MagSetWindowSource(IntPtr window, Rect source);
    [DllImport("Magnification.dll")] private static extern bool MagSetWindowTransform(IntPtr window, ref Transform transform);

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateWindowEx(int exStyle, string name, string title, int style,
        int x, int y, int width, int height, IntPtr parent, IntPtr menu, IntPtr module, IntPtr parameter);

    [DllImport("user32.dll")] private static extern bool SetLayeredWindowAttributes(IntPtr window, uint key, byte alpha, uint flags);
    [DllImport("user32.dll")] private static extern bool InvalidateRect(IntPtr window, IntPtr rect, bool erase);

    private readonly Surface surface;
    private readonly IntPtr magnifier;
    private readonly Timer timer;
    private Rect origin;
    private bool disposed;

    public NanoKvmProjector(Rectangle destination)
    {
        if (!MagInitialize())
            throw new InvalidOperationException("Windows could not start the magnification compositor.");
        try
        {
            surface = new Surface {
                FormBorderStyle = FormBorderStyle.None, ShowInTaskbar = false, TopMost = true,
                StartPosition = FormStartPosition.Manual, Bounds = destination, BackColor = Color.Black
            };
            if (!SetLayeredWindowAttributes(surface.Handle, 0, 255, 2))
                throw new InvalidOperationException("Windows could not prepare the HDMI projection window.");
            magnifier = CreateWindowEx(0, "Magnifier", "", 0x50000001, 0, 0,
                destination.Width, destination.Height, surface.Handle, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
            if (magnifier == IntPtr.Zero)
                throw new InvalidOperationException("Windows could not create the magnification surface.");
            timer = new Timer { Interval = 17 };
            timer.Tick += delegate { RefreshSurface(); };
        }
        catch
        {
            if (surface != null) surface.Dispose();
            MagUninitialize();
            throw;
        }
    }

    public void Show(Rectangle source)
    {
        origin = new Rect { Left = source.Left, Top = source.Top, Right = source.Right, Bottom = source.Bottom };
        var transform = new Transform {
            X = (float)surface.ClientSize.Width / source.Width,
            Y = (float)surface.ClientSize.Height / source.Height,
            W = 1
        };
        if (!MagSetWindowTransform(magnifier, ref transform) || !MagSetWindowSource(magnifier, origin))
            throw new InvalidOperationException("Windows rejected the source monitor for projection.");
        if (!surface.Visible) surface.Show();
        timer.Start();
        RefreshSurface();
    }

    private void RefreshSurface()
    {
        MagSetWindowSource(magnifier, origin);
        InvalidateRect(magnifier, IntPtr.Zero, false);
    }

    public void Hide()
    {
        timer.Stop();
        surface.Hide();
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        timer.Dispose();
        surface.Dispose();
        MagUninitialize();
    }
}
