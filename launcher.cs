// Starts app\app.py with the Python that is packed next to this program.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Minecraft Optimizer")]
[assembly: AssemblyProduct("Minecraft Optimizer")]
[assembly: AssemblyVersion("1.0.0.0")]

static class Launcher
{
    static void Main()
    {
        string here = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(here, @"runtime\pythonw.exe"), app = Path.Combine(here, @"app\app.py");
        if (!File.Exists(python) || !File.Exists(app))
        {
            Tell("Some files are missing.\n\nIf you opened this from inside the zip, close it, right-click the zip, choose Extract All, and start it from the new folder.");
            return;
        }
        try
        {
            var start = new ProcessStartInfo(python, "\"" + app + "\"") { UseShellExecute = false, WorkingDirectory = here };
            using (var run = Process.Start(start))
                if (run.WaitForExit(8000) && run.ExitCode != 0)
                    Tell("It could not start (code " + run.ExitCode + ").\n\nLook in log.txt in the folder \"Minecraft Optimizer backups\" in your user folder.");
        }
        catch (Exception e) { Tell("Windows did not let it start.\n\n" + e.Message); }
    }

    static void Tell(string text) { MessageBox.Show(text, "Minecraft Optimizer", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
}
