$ErrorActionPreference='Stop'
function Read-Json([string]$p) {return ([IO.File]::ReadAllText($p)|ConvertFrom-Json)}
function Local-Asset([string]$value,[string]$folder) {
    $start=$prefix+'/'+$folder+'/'
    if(!$value.StartsWith($start,[StringComparison]::Ordinal)){throw ('Unexpected '+$folder+' reference')}
    $name=$value.Substring($start.Length)
    if(!$name -or $name -ne [IO.Path]::GetFileName($name) -or $name -match '[:\\/]' -or $name -in @('.','..')){throw 'Invalid resource name'}
    if($folder -eq 'Fonts' -and $name -notin @('RobotoCondensed-Black.ttf','Roboto-Black.ttf','POPPINS-BLACKITALIC.TTF')){throw 'Unexpected font file'}
    $file=Join-Path (Join-Path $root $folder) $name
    if(![IO.File]::Exists($file)){throw ('Missing media: '+$name)}
    return ($base+'/'+$folder+'/'+$name)
}
try {
    $root=[IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')
    $logical=if($env:WB_BIND_STAGED_TARGET){[IO.Path]::GetFullPath($env:WB_BIND_STAGED_TARGET).TrimEnd('\')}else{$root}
    $base=$logical.Replace('\','/');$token='__WORKBENCH_DRAFT_ROOT__'
    $cf=Join-Path $root 'draft_content.json';$mf=Join-Path $root 'draft_meta_info.json'
    $d=Read-Json $cf;$m=Read-Json $mf;$v=Read-Json (Join-Path $root 'draft_virtual_store.json')
    if($m.draft_id -ne $d.id){throw 'Draft ID mismatch'}
    $bound=($m.draft_fold_path -eq $base)
    if(!$bound -and $m.draft_fold_path -ne $token){throw 'Use a fresh exported ZIP.'}
    $prefix=if($bound){$base}else{$token}
    $media=@{}
    foreach($a in @($d.materials.videos)+@($d.materials.audios)){
        $id=$a.local_material_id;$a.path=Local-Asset $a.path 'Resources'
        if($id -cnotmatch '^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$'){throw 'Invalid local material ID'}
        if($media.ContainsKey($id) -and $media[$id] -cne $a.path){throw 'Local media ID mismatch'}
        $media[$id]=$a.path
    }
    foreach($t in @($d.materials.texts)){
        if(!$t.font_path){continue}
        $orig=$t.font_path;$dest=Local-Asset $orig 'Fonts';$inside=$t.content|ConvertFrom-Json
        foreach($s in @($inside.styles)){if($s.font.path -cne $orig){throw 'Invalid styled font'};$s.font.path=$dest}
        $t.font_path=$dest;$t.content=$inside|ConvertTo-Json -Depth 100 -Compress
    }
    $buckets=@($m.draft_materials|Where-Object {$_.type -eq 0})
    $vs=@($v.draft_virtual_store|Where-Object {$_.type -eq 1})
    if($buckets.Count -ne 1 -or $vs.Count -ne 1){throw 'Missing local media catalog'}
    $rows=@{};$nodes=@{}
    foreach($r in $buckets[0].value){
        $id=$r.id;$r.file_Path=Local-Asset $r.file_Path 'Resources'
        if($id -cne $id.ToLowerInvariant() -or $rows.ContainsKey($id) -or !$media.ContainsKey($id) -or $r.file_Path -cne $media[$id]){throw 'Invalid local media catalog entry'}
        $rows[$id]=$true
    }
    foreach($n in $vs[0].value){
        $id=$n.child_id
        if($null -eq $n.parent_id -or $n.parent_id -cne '' -or $id -cne $id.ToLowerInvariant() -or !$rows.ContainsKey($id) -or $nodes.ContainsKey($id)){throw 'Invalid virtual media catalog'}
        $nodes[$id]=$true
    }
    if(!$media.Count -or $rows.Count -ne $media.Count -or $nodes.Count -ne $rows.Count){throw 'Incomplete local media catalog'}
    if($bound){Write-Host ('Already bound here. '+$rows.Count+' local assets verified.');exit 0}
    $m.draft_fold_path=$base;$m.draft_root_path=[IO.Path]::GetDirectoryName($logical).Replace('\','/')
    $enc=New-Object Text.UTF8Encoding($false)
    $suffix='.'+[guid]::NewGuid().ToString('N')
    $tf=$cf+$suffix;$tm=$mf+$suffix;$bc=$tf+'.bak';$bm=$tm+'.bak'
    try{
        [IO.File]::WriteAllText($tf,($d|ConvertTo-Json -Depth 100 -Compress),$enc)
        [IO.File]::WriteAllText($tm,($m|ConvertTo-Json -Depth 100 -Compress),$enc)
        [IO.File]::Replace($tf,$cf,$bc)
        try{[IO.File]::Replace($tm,$mf,$bm)}catch{[IO.File]::Copy($bc,$cf,$true);throw}
    }finally{foreach($f in @($tf,$tm,$bc,$bm)){if([IO.File]::Exists($f)){[IO.File]::Delete($f)}}}
    Write-Host ('Ready. '+$rows.Count+' local media items linked to the timeline and media bin.');exit 0
}catch{Write-Host $_.Exception.Message;exit 1}
