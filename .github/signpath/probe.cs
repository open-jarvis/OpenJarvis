using System;
using System.Reflection;

[assembly: AssemblyProduct("OpenJarvis")]
[assembly: AssemblyVersion("0.0.0.0")]
[assembly: AssemblyFileVersion("0.0.0.0")]
[assembly: AssemblyInformationalVersion("0.0.0")]

internal static class SigningProbe
{
    private static void Main()
    {
        Console.WriteLine("OpenJarvis SignPath integration test; not a desktop release.");
    }
}
