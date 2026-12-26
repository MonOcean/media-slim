using System.Windows;
using System.Windows.Threading;

namespace MediaSlim.App;

/// <summary>Application entry point. The window owns the tray icon and view model.</summary>
public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        DispatcherUnhandledException += OnDispatcherUnhandledException;
        try
        {
            var window = new MainWindow();
            MainWindow = window;
            window.Show();
        }
        catch (Exception ex)
        {
            // Data directory failure used to escape the MainWindow constructor and silently
            // terminate the process. Show an actionable message instead of crashing.
            ShowStartupFailure(ex);
            Shutdown(1);
        }
    }

    private void OnDispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        e.Handled = true;
        try
        {
            MessageBox.Show(
                "MediaSlim 发生无法恢复的错误，即将退出。\n\n" +
                $"{e.Exception.GetType().Name}: {e.Exception.Message}\n\n" +
                "请检查数据目录（默认 %LOCALAPPDATA%\\MediaSlim）是否可写，或设置环境变量 MEDIASLIM_DATA_DIR 指向当前用户可写的目录后重试。",
                "MediaSlim", MessageBoxButton.OK, MessageBoxImage.Error);
        }
        catch { /* last-resort message must not mask the original failure */ }
        Shutdown(1);
    }

    private static void ShowStartupFailure(Exception ex)
    {
        try
        {
            MessageBox.Show(
                "MediaSlim 无法启动。\n\n" + ex.Message +
                "\n\n请检查默认数据目录 %LOCALAPPDATA%\\MediaSlim 是否可以创建和写入；" +
                "也可以设置环境变量 MEDIASLIM_DATA_DIR 指向一个当前用户可写的固定目录后重试。",
                "MediaSlim 启动失败", MessageBoxButton.OK, MessageBoxImage.Error);
        }
        catch { /* no window/display available: exit gracefully */ }
    }
}
