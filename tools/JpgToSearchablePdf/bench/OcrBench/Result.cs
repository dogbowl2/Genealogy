using System.Diagnostics.CodeAnalysis;

namespace JpgToSearchablePdf;

/// <summary>Outcome of an operation that can fail for an expected reason: a value or an error message.</summary>
public readonly record struct Result<T>(T? Value, string? Error)
{
    [MemberNotNullWhen(true, nameof(Value))]
    [MemberNotNullWhen(false, nameof(Error))]
    public bool IsSuccess => Error is null;

    public static Result<T> Ok(T value) => new(value, null);

    public static Result<T> Fail(string error) => new(default, error);
}
