#:project ../SRAFrontend/SRAFrontend/SRAFrontend.csproj
#:property PublishAot=false

using System.IO.Compression;
using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using SRAFrontend.Utils;

// 从仓库根目录执行 dotnet run --file tests/InstallList.cs
using var temp = new TempDirectory();
var root = temp.Path;
var list = Path.Combine(root, ".sra-installed.json");
var zip = Path.Combine(root, "update.zip");
using (var archive = ZipFile.Open(zip, ZipArchiveMode.Create))
{
    archive.CreateEntry("SRA.exe");
    archive.CreateEntry("tasks/new.py");
}
var files = ZipUtil.Unzip(zip, root);
InstallList.Sync(root, files, NullLogger.Instance);
if (File.Exists(list)) throw new Exception("便携版不应创建清单");

foreach (var name in new[] { "SRA-uninstall.exe", "keep.dll", "user.txt", "hotfix.py" })
    File.WriteAllText(Path.Combine(root, name), "");
File.WriteAllText(list, """["SRA.exe","keep.dll","removed.dll"]""");
InstallList.Sync(root, files, NullLogger.Instance);
InstallList.Sync(root, ["hotfix.py", @"tasks\new.py"], NullLogger.Instance);
var actual = JsonSerializer.Deserialize<string[]>(File.ReadAllText(list))!;
if (actual.Length != 4 || !actual.ToHashSet().SetEquals(["SRA.exe", "keep.dll", "tasks/new.py", "hotfix.py"]))
    throw new Exception("更新后的卸载清单不符合预期");

var before = File.ReadAllText(list);
InstallList.Sync(root, ["../outside"], NullLogger.Instance);
if (File.ReadAllText(list) != before) throw new Exception("异常路径不应破坏原清单");

sealed class TempDirectory : IDisposable
{
    public string Path { get; } = Directory.CreateTempSubdirectory().FullName;
    public void Dispose() => Directory.Delete(Path, true);
}
