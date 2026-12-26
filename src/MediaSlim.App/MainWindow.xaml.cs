using System.ComponentModel;
using System.Windows;
using MediaSlim.App.ViewModels;
using Drawing = System.Drawing;
using WinForms = System.Windows.Forms;

namespace MediaSlim.App;

public partial class MainWindow : Window
{
    private readonly MainViewModel _viewModel;
    private WinForms.NotifyIcon? _trayIcon;
    private bool _forceExit;

    public MainWindow()
    {
        InitializeComponent();
        _viewModel = new MainViewModel();
        DataContext = _viewModel;
        _viewModel.NotificationRequested += OnNotificationRequested;
        _viewModel.ExitRequested += OnExitRequested;
        Loaded += OnLoaded;
        Closing += OnClosing;
        CreateTrayIcon();
    }

    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        if (!string.IsNullOrWhiteSpace(_viewModel.DataDirectoryNotice))
            MessageBox.Show(this, _viewModel.DataDirectoryNotice, "MediaSlim 数据目录", MessageBoxButton.OK, MessageBoxImage.Warning);
        try { await _viewModel.InitializeAsync(); }
        catch (Exception ex)
        {
            MessageBox.Show(this, "初始化失败：" + ex.Message, "MediaSlim", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private void CreateTrayIcon()
    {
        try
        {
            _trayIcon = new WinForms.NotifyIcon
            {
                Icon = Drawing.SystemIcons.Application,
                Text = "MediaSlim",
                Visible = true,
            };
            var menu = new WinForms.ContextMenuStrip();
            menu.Items.Add("打开 MediaSlim", null, (_, _) => ShowFromTray());
            menu.Items.Add("退出", null, async (_, _) => await ExitApplicationAsync());
            _trayIcon.ContextMenuStrip = menu;
            _trayIcon.DoubleClick += (_, _) => ShowFromTray();
        }
        catch
        {
            _trayIcon = null;
        }
    }

    private void ShowFromTray()
    {
        Dispatcher.BeginInvoke(() =>
        {
            Show();
            if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
            Activate();
        });
    }

    private void OnNotificationRequested(string message)
    {
        Dispatcher.BeginInvoke(() =>
        {
            try
            {
                _trayIcon?.ShowBalloonTip(6000, "MediaSlim", message,
                    message.Contains("失败原件保留") ? WinForms.ToolTipIcon.Warning : WinForms.ToolTipIcon.Info);
            }
            catch { /* notification is best effort */ }
        });
    }

    private async void OnExitRequested() => await ExitApplicationAsync();

    private async Task ExitApplicationAsync()
    {
        if (_forceExit) return;
        if (_viewModel.CurrentJobId is not null)
        {
            var answer = MessageBox.Show(this,
                "退出前会把未完成任务安全暂停并持久化，下次可从历史恢复。\n已删除的源文件不可恢复。\n\n继续退出？",
                "MediaSlim", MessageBoxButton.YesNo, MessageBoxImage.Question);
            if (answer != MessageBoxResult.Yes) return;
        }
        await _viewModel.PauseCurrentForExitAsync();
        _forceExit = true;
        try { _trayIcon?.Dispose(); } catch { }
        _trayIcon = null;
        Close();
        Application.Current.Shutdown();
    }

    private void OnClosing(object? sender, CancelEventArgs e)
    {
        if (_forceExit) return;
        e.Cancel = true;
        Hide();
        try
        {
            _trayIcon?.ShowBalloonTip(2500, "MediaSlim",
                "窗口已收起到托盘，任务继续。彻底退出请使用托盘菜单“退出”。", WinForms.ToolTipIcon.Info);
        }
        catch { }
    }
}
