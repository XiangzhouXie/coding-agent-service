"""Keep permission descriptions small while retaining the full program-side allowlist."""


def allowed_files_context(files: tuple[str, ...]) -> str:
    description = ", ".join(files)
    if len(description) <= 3000:
        return description
    roots = sorted({name.split("/")[0] for name in files})
    return (
        f"程序登记了 {len(files)} 个允许修改的文件。"
        f"所在顶层目录或文件包括：{', '.join(roots[:30])}。"
        "按目录查看文件，分段定位与问题相关的源码。"
        "仅修改解决原始问题必需的源码，完整权限列表由程序校验。"
    )
