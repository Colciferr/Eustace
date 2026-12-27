# Lists every Eustace that Windows Installer knows of for this account, one per line: version|scope|product code.
# scope is "account" for an install for one account and "machine" for one for every account. Windows finds them
# by the installer's upgrade code (installer/eustace.wxs), the way a newer installer finds the one it replaces.
$installer = New-Object -ComObject WindowsInstaller.Installer
foreach ($code in @($installer.RelatedProducts("{6B321EFB-91CD-4454-8947-14E763258C4E}"))) {
  $scope = if ($installer.ProductInfo($code, "AssignmentType") -eq "1") { "machine" } else { "account" }
  "$($installer.ProductInfo($code, 'VersionString'))|$scope|$code"
}
