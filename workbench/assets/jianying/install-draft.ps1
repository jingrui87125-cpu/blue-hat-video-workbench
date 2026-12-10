[CmdletBinding()]param([string]$DraftRoot, [switch]$NoLaunch)
$ErrorActionPreference='Stop'
function Read-Json([string]$path) { return ([IO.File]::ReadAllText($path)|ConvertFrom-Json) }
function Safe-Directory([string]$path) {
    if (-not [IO.Directory]::Exists($path)) {throw "草稿目录不存在。请在剪映的设置中确认草稿位置。"}
    return [IO.Path]::GetFullPath($path).TrimEnd('\')
}
function Find-Root {
    $user=Join-Path $env:LOCALAPPDATA 'JianyingPro\User Data'
    $custom=$null
    $ini=Join-Path $user 'Config\globalSetting'
    if ([IO.File]::Exists($ini)) {
        foreach ($line in [IO.File]::ReadLines($ini)) {
            if ($line -match '^\s*currentCustomDraftPath\s*=(.*)$') {
                $custom=$matches[1].Trim().Trim('"').Replace('\\','\')
            }
        }
    }
    if ($custom) {return (Safe-Directory $custom)}
    $default=Join-Path $user 'Projects\com.lveditor.draft'
    return (Safe-Directory $default)
}
function Show-Editor {
    $exe=$null
    foreach($h in @('Registry::HKEY_CURRENT_USER\Software\Classes','Registry::HKEY_CLASSES_ROOT')) {
        try {
            $reg=Get-Item -LiteralPath ($h+'\JianyingPro.JYPack\shell\open\command') -ErrorAction Stop
            $cmd=[string]$reg.GetValue('')
            if ($cmd -match '^\s*"([^"]+\\JianyingPro\.exe)"\s+-open-draft-pack\b' -and [IO.File]::Exists($matches[1])) {$exe=$matches[1];break}
        } catch {}
    }
    if ($exe) {Start-Process -FilePath $exe; return}
    Write-Host '未找到剪映注册的启动程序。草稿已保留，请从开始菜单打开剪映专业版。'
}
function Manifest-Files($m,[string]$src) {
    $result=@()
    foreach ($e in $m.files) {
        $rel=[string]$e.path
        # The workbench creates only top-level metadata, media, fonts and notices.
        if ($rel -notmatch '^(?:draft_(?:content|meta_info|virtual_store)\.json|bind-media\.(?:cmd|ps1)|使用说明\.txt|(?:Resources|Fonts|licenses)/[^/\\:<>|?*"]+)$' -or $rel -match '(?:^|/)\.{1,2}(?:/|$)' -or $e.sha256 -notmatch '^[0-9a-f]{64}$'){throw '包内文件清单无效，请重新导出。'}
        $full=Join-Path $src $rel
        $item=Get-Item -LiteralPath $full -ErrorAction Stop
        if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or ($item.Directory.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw '包内素材路径无效。'}
        if($item.Length -ne [long]$e.size){throw "素材校验失败：$rel"}
        $result+=$e
    }
    return $result
}
$mutex=$null;$locked=$false;$temp=$null
try {
    $pkg=Read-Json (Join-Path $PSScriptRoot 'workbench-package.json')
    if($pkg.schema -ne 1 -or $pkg.key -notmatch '^[0-9a-f]{64}$' -or $pkg.folder -notmatch '^工作台_[^\\/:<>|?*"]+$' -or $pkg.draft_id -notmatch '^[A-F0-9-]{36}$'){throw '草稿包缺少有效的安装信息。'}
    $src=Join-Path $PSScriptRoot ([string]$pkg.folder)
    if ((Get-Item -LiteralPath $src).Attributes -band [IO.FileAttributes]::ReparsePoint){throw '草稿来源位置无效。'}
    $meta=Read-Json (Join-Path $src 'draft_meta_info.json')
    if($meta.draft_id -ne $pkg.draft_id -or $meta.draft_fold_path -ne '__WORKBENCH_DRAFT_ROOT__'){throw '请从工作台下载的完整 ZIP 重新解压。'}
    $root=if($DraftRoot){Safe-Directory $DraftRoot}else{Find-Root}
    if ($src.StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase) -or $root.StartsWith($src+'\',[StringComparison]::OrdinalIgnoreCase) -or $src -eq $root){throw '请先把 ZIP 解压到下载或桌面文件夹，再使用一键打开。'}
    $hash=[Security.Cryptography.SHA256]::Create()
    try {$lockid=[BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))).Replace('-','')} finally {$hash.Dispose()}
    $mutex=New-Object Threading.Mutex($false,('Local\SocialVideoJianyingImport_'+$lockid))
    try {$locked=$mutex.WaitOne(30000)} catch [Threading.AbandonedMutexException] {$locked=$true}
    if(-not $locked){throw '其他草稿正在安装。请稍后再试。'}
    $out=$null
    foreach($d in [IO.Directory]::EnumerateDirectories($root)){
        $record=Join-Path $d '.workbench-install.json'
        if([IO.File]::Exists($record)) {
            try {$r=Read-Json $record;if($r.key -eq $pkg.key -and ([IO.File]::Exists((Join-Path $d 'draft_content.json'))) -and ([IO.File]::Exists((Join-Path $d 'draft_meta_info.json')))) {$out=$d;break}}catch{}
        }
    }
    if($out) {Write-Host ('已安装过本草稿，保留所有人工修改：'+$out)}
    else {
        $entries=Manifest-Files $pkg $src
        $leaf=[string]$pkg.folder;$out=Join-Path $root $leaf;$i=1
        while([IO.Directory]::Exists($out) -or [IO.File]::Exists($out)){$i++;$out=Join-Path $root ($leaf+' ('+$i+')')}
        $parent=[IO.Directory]::GetParent($root);if(-not $parent){throw '请使用专门的剪映草稿目录。'}
        $temp=Join-Path $parent.FullName ('.workbench-draft-'+[guid]::NewGuid().ToString('N'))
        [void][IO.Directory]::CreateDirectory($temp)
        foreach($e in $entries){
            $dest=Join-Path $temp ([string]$e.path)
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest))
            [IO.File]::Copy((Join-Path $src ([string]$e.path)),$dest,$false)
            $h=[Security.Cryptography.SHA256]::Create();$stream=[IO.File]::OpenRead($dest);try{$sig=[BitConverter]::ToString($h.ComputeHash($stream)).Replace('-','')}finally{$stream.Dispose();$h.Dispose()};if($sig -ne $e.sha256){throw ('素材校验失败：'+$e.path)}
        }
        $oldTarget=$env:WB_BIND_STAGED_TARGET
        try {
            $env:WB_BIND_STAGED_TARGET=$out
            Push-Location -LiteralPath $temp
            try {& $env:ComSpec /d /c 'bind-media.cmd --quiet';if($LASTEXITCODE){throw '项目素材绑定失败。'}}finally{Pop-Location}
        }finally{$env:WB_BIND_STAGED_TARGET=$oldTarget}
        $bound=Read-Json (Join-Path $temp 'draft_meta_info.json')
        if ($bound.draft_id -ne $pkg.draft_id -or $bound.draft_fold_path.Replace('/','\') -ne $out){throw '新草稿路径校验失败。'}
        [IO.File]::WriteAllText((Join-Path $temp '.workbench-install.json'),(@{key=$pkg.key;draft_id=$pkg.draft_id}|ConvertTo-Json -Compress),(New-Object Text.UTF8Encoding($false)))
        [IO.Directory]::Move($temp,$out);$temp=$null
        Write-Host ('新草稿已安装：'+$out)
    }
    Write-Host ('在剪映草稿首页选择「'+$meta.draft_name+'」。如已打开首页，请返回首页刷新。')
    if(-not $NoLaunch){Show-Editor}
    exit 0
}catch{Write-Host ('未能完成：'+$_.Exception.Message);exit 1}
finally{
    if($temp -and $parent -and ([IO.Path]::GetDirectoryName($temp) -eq $parent.FullName) -and [IO.Path]::GetFileName($temp) -match '^\.workbench-draft-[0-9a-f]{32}$' -and [IO.Directory]::Exists($temp)){[IO.Directory]::Delete($temp,$true)}
    if($locked){$mutex.ReleaseMutex()};if($mutex){$mutex.Dispose()}
}
